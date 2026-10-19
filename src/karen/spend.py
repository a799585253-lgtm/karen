"""One budget for the whole machine, not one per state directory.

The previous version kept spend in the instance database. That made the cap
decorative: a new `--state` directory started at zero, and turning enforcement
off for a demo silently lifted the ceiling everywhere. This module keeps the
grant and the call record in a single file outside any instance, so restarting,
switching models or entering through another command cannot reset it.

Rules:
  - a grant is created by the operator, with a name attached
  - attempts and money are both capped, whichever runs out first stops calls
  - an unknown cost keeps its reservation; it never reads as zero
  - the ledger is the only place that decides whether a call may start
"""
from __future__ import annotations

import json
import os
import sqlite3
import time

DEFAULT_DIR = os.path.expanduser("~/.local/state/karen")
DB = "spend.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS grants (
    id          TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    attempt_cap INTEGER NOT NULL,
    fen_cap     INTEGER NOT NULL,
    created_at  REAL NOT NULL,
    note        TEXT
);
CREATE TABLE IF NOT EXISTS calls (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_id  TEXT NOT NULL,
    at        REAL NOT NULL,
    instance  TEXT,
    model     TEXT,
    in_tokens INTEGER,
    out_tokens INTEGER,
    cost_fen  INTEGER,
    status    TEXT NOT NULL,
    held_fen  INTEGER NOT NULL DEFAULT 0,
    error     TEXT
);
CREATE INDEX IF NOT EXISTS calls_grant ON calls(grant_id);
"""


def _connect(path: str | None = None) -> sqlite3.Connection:
    p = path or os.path.join(DEFAULT_DIR, DB)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p, timeout=15, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=15000")
    c.executescript(SCHEMA)
    return c


def grant(conn: sqlite3.Connection, label: str, attempts: int, fen: int,
          note: str = "") -> str:
    gid = f"grant-{int(time.time())}-{label}"
    conn.execute("INSERT INTO grants(id,label,attempt_cap,fen_cap,created_at,note)"
                 " VALUES(?,?,?,?,?,?)", (gid, label, attempts, fen, time.time(), note))
    return gid


def active(conn: sqlite3.Connection) -> sqlite3.Row | None:
    # Newest grant wins; older ones stay for the record.
    return conn.execute("SELECT * FROM grants ORDER BY created_at DESC LIMIT 1").fetchone()


def usage(conn: sqlite3.Connection, gid: str) -> dict:
    r = conn.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(cost_fen),0) c,"
        " COALESCE(SUM(held_fen),0) h FROM calls WHERE grant_id=?", (gid,)).fetchone()
    unknown = conn.execute(
        "SELECT COALESCE(SUM(held_fen),0) h FROM calls"
        " WHERE grant_id=? AND status='unknown'", (gid,)).fetchone()["h"]
    return {"attempts": r["n"], "used_fen": r["c"], "held_fen": r["h"],
            "unknown_fen": unknown}


class Exhausted(RuntimeError):
    pass


def begin(conn: sqlite3.Connection, instance: str, model: str, held_fen: int) -> tuple[str, str]:
    """Reserve one attempt before the request leaves the machine."""
    g = active(conn)
    if g is None:
        raise Exhausted("no grant: a human must authorise a batch first")
    u = usage(conn, g["id"])
    if u["attempts"] >= g["attempt_cap"]:
        raise Exhausted(f"attempt cap reached ({u['attempts']}/{g['attempt_cap']})")
    if u["used_fen"] + u["held_fen"] + held_fen > g["fen_cap"]:
        raise Exhausted(f"money cap reached ({u['used_fen']}+{u['held_fen']}"
                        f"+{held_fen} > {g['fen_cap']} fen)")
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            "INSERT INTO calls(grant_id,at,instance,model,status,held_fen)"
            " VALUES(?,?,?,?,'running',?)",
            (g["id"], time.time(), instance, model, held_fen))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return g["id"], str(cur.lastrowid)


def finish(conn: sqlite3.Connection, call_id: str, *, status: str,
           in_tokens: int | None, out_tokens: int | None,
           cost_fen: int | None, error: str | None = None) -> None:
    # A known cost releases the reservation; an unknown one keeps it, because
    # the money may already be gone and must keep occupying the cap.
    if status == "unknown":
        conn.execute("UPDATE calls SET status=?, in_tokens=?, out_tokens=?,"
                     " error=? WHERE id=?",
                     (status, in_tokens, out_tokens, error, call_id))
    else:
        conn.execute("UPDATE calls SET status=?, in_tokens=?, out_tokens=?, cost_fen=?,"
                     " held_fen=0, error=? WHERE id=?",
                     (status, in_tokens, out_tokens, cost_fen, error, call_id))


def connect(path: str | None = None) -> sqlite3.Connection:
    """The one way to open the ledger. KAREN_SPEND_DB wins when set, so a test
    or a separate profile cannot accidentally read the machine's real ledger."""
    return _connect(path or os.environ.get("KAREN_SPEND_DB"))


def summary(conn: sqlite3.Connection) -> dict:
    g = active(conn)
    if g is None:
        return {"grant": None, "attempts": 0, "cap": 0, "used_fen": 0, "fen_cap": 0,
                "held_fen": 0, "unknown_fen": 0, "avail_fen": 0, "left_attempts": 0}
    u = usage(conn, g["id"])
    # unknown money is already inside held_fen; subtracting both would charge it
    # twice. Available = what is neither spent nor currently reserved.
    avail = max(0, g["fen_cap"] - u["used_fen"] - u["held_fen"])
    return {"grant": g["label"], "id": g["id"], "attempts": u["attempts"],
            "cap": g["attempt_cap"], "used_fen": u["used_fen"],
            "held_fen": u["held_fen"], "unknown_fen": u["unknown_fen"],
            "fen_cap": g["fen_cap"], "avail_fen": avail,
            "left_attempts": max(0, g["attempt_cap"] - u["attempts"]),
            "note": g["note"]}


def import_legacy(conn: sqlite3.Connection, rows: list[dict], gid: str) -> int:
    """Seed the ledger with calls that already happened elsewhere, so the
    record starts truthful instead of resetting to zero."""
    n = 0
    for r in rows:
        conn.execute(
            "INSERT INTO calls(grant_id,at,instance,model,in_tokens,out_tokens,"
            "cost_fen,status,held_fen) VALUES(?,?,?,?,?,?,?,?,0)",
            (gid, r.get("at", time.time()), r.get("instance"), r.get("model"),
             r.get("in_tokens"), r.get("out_tokens"), r.get("cost_fen"),
             r.get("status", "ok")))
        n += 1
    return n


if __name__ == "__main__":
    c = _connect()
    print(json.dumps(summary(c), ensure_ascii=False, indent=1))
