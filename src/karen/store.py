"""Persistent state. One writer, append-only history, hash-chained.

The design constraint that drives everything here: an external effect (writing a
file, calling a model) cannot be rolled back by a database transaction. So the
record is split into intent -> attempt(running) -> receipt, and a process that
dies mid-flight leaves a `running` attempt that recovery must reconcile rather
than assume succeeded.
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager

from . import core
from .core import (Clock, ConflictingDuplicate, Duplicate, InvalidSchema, KarenError,
                   StaleState)

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")


class Store:
    def __init__(self, db_path: str, clock: Clock | None = None):
        self.path = db_path
        self.clock = clock or Clock()
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self.conn = sqlite3.connect(db_path, isolation_level=None, timeout=15.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA busy_timeout=15000")

    # ---------------------------------------------------------------- schema
    def migrate(self) -> None:
        """Idempotent: apply schema, then record the version once.

        A migration that runs twice must not duplicate rows or reset counters,
        so the version check happens inside the same immediate transaction.
        """
        with open(SCHEMA_PATH, encoding="utf-8") as f:
            ddl = f.read()
        stmts = _split_sql(ddl)
        # PRAGMAs such as journal_mode cannot be changed inside a transaction,
        # so they are applied first, outside the DDL transaction.
        for stmt in stmts:
            if stmt.upper().startswith("PRAGMA"):
                try:
                    self.conn.execute(stmt)
                except sqlite3.Error:
                    pass
        with self.tx():
            for stmt in stmts:
                if stmt.upper().startswith("PRAGMA"):
                    continue
                self.conn.execute(stmt)
            row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is None:
                self.conn.execute("INSERT INTO meta(key,value) VALUES('schema_version',?)",
                                  (core.SCHEMA_VERSION,))
            elif row["value"] != core.SCHEMA_VERSION:
                old = tuple(int(x) for x in row["value"].split("."))
                new = tuple(int(x) for x in core.SCHEMA_VERSION.split("."))
                if old > new:
                    raise InvalidSchema("database is newer than this build",
                                        detail={"found": row["value"],
                                                "build": core.SCHEMA_VERSION})
                # Older databases are upgraded in place by the additive
                # migrations above; refusing them would strand real state.
                self.conn.execute("UPDATE meta SET value=? WHERE key='schema_version'",
                                  (core.SCHEMA_VERSION,))
        self._additive_migrations()

    def _additive_migrations(self) -> None:
        """Add columns that later code depends on, without dropping data.

        `CREATE TABLE IF NOT EXISTS` silently leaves an older database without a
        new column, and the first INSERT then fails at runtime. A missing column
        is checked explicitly so an old instance keeps working.
        """
        want = {
            "execution_receipts": [("observation_event", "INTEGER")],
            "boundaries": [("kind", "TEXT NOT NULL DEFAULT 'requirement'"),
                           ("status", "TEXT NOT NULL DEFAULT 'active'"),
                           ("expires_at", "REAL"), ("claim", "TEXT"),
                           ("source_event", "INTEGER")],
            "world_actions": [("outcome_code", "TEXT")],
            "plans": [("action", "TEXT"), ("target", "TEXT"),
                      ("params", "TEXT NOT NULL DEFAULT '{}'"),
                      ("completion_test", "TEXT"), ("result_event", "INTEGER"),
                      ("tries", "INTEGER NOT NULL DEFAULT 0"), ("last_error", "TEXT")],
        }
        for table, cols in want.items():
            have = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if not have:
                continue
            for name, typ in cols:
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")

    # ---------------------------------------------------------------- tx
    @contextmanager
    def tx(self):
        """Immediate transaction: the write lock is taken at BEGIN, not at the
        first write, so two processes cannot interleave a read-then-write."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

    # ---------------------------------------------------------------- events
    def last_seq_hash(self) -> tuple[int, str]:
        row = self.conn.execute("SELECT seq, hash FROM events ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return 0, core.GENESIS
        return int(row["seq"]), row["hash"]

    def append(self, kind: str, producer: str, origin_kind: str, payload: dict, *,
               parents: list[int] | None = None, episode: str | None = None,
               occurred_at: float | None = None, conn=None) -> int:
        parents = parents or []
        now = self.clock.now()
        seq, prev = self.last_seq_hash()
        seq += 1
        digest = core.payload_hash(payload)
        h = core.event_hash(prev=prev, seq=seq, kind=kind, producer=producer,
                            origin_kind=origin_kind, occurred_at=occurred_at or now,
                            observed_at=now, payload_digest=digest, causal_parents=parents)
        cur = (conn or self.conn).execute(
            "INSERT INTO events(seq,kind,producer,origin_kind,occurred_at,observed_at,"
            "payload,payload_digest,causal_parents,prev_hash,hash,episode)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (seq, kind, producer, origin_kind, occurred_at or now, now, core.canon(payload),
             digest, core.canon(parents), prev, h, episode))
        return int(cur.lastrowid or 0)

    def verify_chain(self) -> tuple[bool, int | None, int]:
        prev = core.GENESIS
        n = 0
        for r in self.conn.execute("SELECT * FROM events ORDER BY id"):
            n += 1
            expect = core.event_hash(
                prev=prev, seq=r["seq"], kind=r["kind"], producer=r["producer"],
                origin_kind=r["origin_kind"], occurred_at=r["occurred_at"],
                observed_at=r["observed_at"], payload_digest=r["payload_digest"],
                causal_parents=json.loads(r["causal_parents"]))
            if r["prev_hash"] != prev or r["hash"] != expect:
                return False, int(r["id"]), n
            if core.payload_hash(json.loads(r["payload"])) != r["payload_digest"]:
                return False, int(r["id"]), n
            prev = r["hash"]
        return True, None, n

    # ---------------------------------------------------------------- beliefs
    def add_belief(self, subject: str, claim: str, origin_kind: str, confidence: float,
                   support: list[int], conn=None) -> int:
        if not (0.0 <= confidence <= 1.0):
            raise InvalidSchema("confidence outside [0,1]", detail={"confidence": confidence})
        now = self.clock.now()
        c = conn or self.conn
        eid = self.append("belief", "kernel", origin_kind,
                          {"subject": subject, "claim": claim, "confidence": confidence,
                           "support": support}, conn=c)
        cur = c.execute(
            "INSERT INTO beliefs(subject,claim,origin_kind,confidence,support_ids,status,"
            "valid_from,event_id) VALUES(?,?,?,?,?,'active',?,?)",
            (subject, claim, origin_kind, confidence, core.canon(support), now, eid))
        return int(cur.lastrowid or 0)

    def active_beliefs(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM beliefs WHERE status='active' ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def supersede_belief(self, belief_id: int, *, reason: str, new_claim: str | None = None,
                         origin_kind: str = "human_testimony", conn=None) -> dict:
        """Corrections never edit. The old row is closed with a valid_to and a
        pointer to its replacement; anything derived from it is marked stale."""
        c = conn or self.conn
        old = c.execute("SELECT * FROM beliefs WHERE id=?", (belief_id,)).fetchone()
        if old is None:
            raise InvalidSchema("unknown belief", detail={"belief_id": belief_id})
        if old["status"] != "active":
            raise Duplicate("belief already closed", detail={"belief_id": belief_id,
                                                             "status": old["status"]})
        now = self.clock.now()
        eid = self.append("belief_superseded", "kernel", origin_kind,
                          {"belief_id": belief_id, "reason": reason,
                           "new_claim": new_claim}, conn=c)
        new_id = None
        if new_claim is not None:
            new_id = self.add_belief(old["subject"], new_claim, origin_kind,
                                     old["confidence"], json.loads(old["support_ids"]), conn=c)
        c.execute("UPDATE beliefs SET status='superseded', valid_to=?, superseded_by=? WHERE id=?",
                  (now, new_id, belief_id))
        # Anything that depended on the closed belief must be re-reviewed.
        stale = []
        for p in c.execute("SELECT id,depends_on FROM plans WHERE status='pending'").fetchall():
            if belief_id in json.loads(p["depends_on"]):
                c.execute("UPDATE plans SET status='stale', stale_reason=? WHERE id=?",
                          (f"belief {belief_id} superseded: {reason}", p["id"]))
                self.append("plan_stale", "kernel", "model_inference",
                            {"plan_id": p["id"], "belief_id": belief_id}, conn=c)
                stale.append(p["id"])
        return {"event": eid, "new_belief": new_id, "stale_plans": stale}

    # ---------------------------------------------------------------- plans
    def add_plan(self, plan_id: str, title: str, depends_on: list[int], *,
                 action: str | None = None, target: str | None = None,
                 params: dict | None = None, completion_test: str | None = None,
                 conn=None) -> None:
        """A plan without an executable step and a completion test is a wish.
        Both are required for anything that claims to be runnable."""
        (conn or self.conn).execute(
            "INSERT INTO plans(id,title,status,depends_on,created_at,action,target,params,"
            "completion_test) VALUES(?,?,'pending',?,?,?,?,?,?)",
            (plan_id, title, core.canon(depends_on), self.clock.now(), action, target,
             core.canon(params or {}), completion_test))
        self.append("plan", "kernel", "model_inference",
                    {"plan_id": plan_id, "title": title, "depends_on": depends_on,
                     "action": action, "target": target, "completion_test": completion_test},
                    conn=conn)

    def bump_plan_try(self, plan_id: str) -> int:
        with self.tx() as c:
            c.execute("UPDATE plans SET tries=tries+1 WHERE id=?", (plan_id,))
            return int(c.execute("SELECT tries FROM plans WHERE id=?",
                                 (plan_id,)).fetchone()["tries"])

    def finish_plan_state(self, plan_id: str, status: str, *, reason: str | None = None,
                          result_event: int | None = None, conn=None) -> None:
        c = conn or self.conn
        c.execute("UPDATE plans SET status=?, stale_reason=COALESCE(?,stale_reason),"
                  " result_event=COALESCE(?,result_event), last_error=? WHERE id=?",
                  (status, reason, result_event, None if status == "done" else reason, plan_id))
        kind = {"done": "plan_done", "failed": "plan_done", "abandoned": "plan_done",
                "pending": "plan", "stale": "plan_stale"}[status]
        self.append(kind, "kernel", "model_inference",
                    {"plan_id": plan_id, "status": status, "reason": reason}, conn=conn)

    def pending_plans(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM plans WHERE status='pending' ORDER BY created_at")]

    def stale_plans(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM plans WHERE status='stale' ORDER BY created_at")]

    def finish_plan(self, plan_id: str, conn=None) -> None:
        self.finish_plan_state(plan_id, "done", conn=conn)

    # ---------------------------------------------------------------- budget
    def ensure_period(self, period: str, limit: int) -> None:
        self.conn.execute("INSERT OR IGNORE INTO budget(period,limit_u,used_u,reserved_u)"
                          " VALUES(?,?,0,0)", (period, limit))

    def reserve(self, period: str, units: int, reservation_id: str, decision_id: str | None = None) -> None:
        """Reservation and the event that records it commit together, so a crash
        cannot leave budget held with no trace or spent with no reservation."""
        with self.tx() as c:
            row = c.execute("SELECT * FROM budget WHERE period=?", (period,)).fetchone()
            if row is None:
                raise InvalidSchema("unknown budget period", detail={"period": period})
            if row["used_u"] + row["reserved_u"] + units > row["limit_u"]:
                raise core.BudgetExhausted("budget would be exceeded",
                                           detail={"period": period, "limit": row["limit_u"],
                                                   "used": row["used_u"],
                                                   "reserved": row["reserved_u"],
                                                   "requested": units})
            c.execute("UPDATE budget SET reserved_u=reserved_u+? WHERE period=?", (units, period))
            c.execute("INSERT INTO reservations(id,period,units,status,created_at)"
                      " VALUES(?,?,?,'held',?)", (reservation_id, period, units, self.clock.now()))
            self.append("budget_reserved", "kernel", "model_inference",
                        {"reservation": reservation_id, "units": units, "period": period,
                         "decision": decision_id}, conn=c)

    def settle(self, reservation_id: str, used: int) -> None:
        with self.tx() as c:
            r = c.execute("SELECT * FROM reservations WHERE id=?", (reservation_id,)).fetchone()
            if r is None:
                raise InvalidSchema("unknown reservation", detail={"id": reservation_id})
            if r["status"] != "held":
                raise Duplicate("reservation already settled", detail={"id": reservation_id})
            c.execute("UPDATE budget SET reserved_u=reserved_u-?, used_u=used_u+? WHERE period=?",
                      (r["units"], used, r["period"]))
            c.execute("UPDATE reservations SET status='settled', settled_at=?, settled_u=?"
                      " WHERE id=?", (self.clock.now(), used, reservation_id))
            self.append("budget_settled", "kernel", "model_inference",
                        {"reservation": reservation_id, "used": used,
                         "released": max(0, r["units"] - used)}, conn=c)

    def budget_state(self, period: str) -> dict:
        r = self.conn.execute("SELECT * FROM budget WHERE period=?", (period,)).fetchone()
        if r is None:
            return {"period": period, "limit": 0, "used": 0, "reserved": 0, "unknown_cost": 0}
        # A reservation still 'held' after a restart means the cost is unknown,
        # not zero. Reporting it as zero would understate spend.
        unknown = self.conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(units),0) u FROM reservations"
            " WHERE period=? AND status='held'", (period,)).fetchone()
        return {"period": period, "limit": r["limit_u"], "used": r["used_u"],
                "reserved": r["reserved_u"], "unknown_cost": unknown["u"],
                "unknown_count": unknown["n"]}

    # ---------------------------------------------------------------- snapshot
    def state_version(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(seq),0) v FROM events").fetchone()
        return int(row["v"])

    def snapshot(self) -> dict:
        return {
            "state_version": self.state_version(),
            "beliefs": self.active_beliefs(),
            "plans_pending": self.pending_plans(),
            "plans_stale": self.stale_plans(),
            "artifacts": [dict(r) for r in self.conn.execute(
                "SELECT path,sha256,bytes FROM artifacts ORDER BY id DESC LIMIT 20")],
        }

    # ---------------------------------------------------------------- recovery
    def reconcile_on_start(self) -> dict:
        """Called once at startup. An attempt left `running` means the process
        died while an external effect may or may not have happened."""
        out = {"chain_ok": None, "bad_id": None, "unknown_attempts": [],
               "stale_reservations": [], "events": 0}
        ok, bad, n = self.verify_chain()
        out["chain_ok"], out["bad_id"], out["events"] = ok, bad, n
        for a in self.conn.execute("SELECT * FROM attempts WHERE status='running'").fetchall():
            self.conn.execute("UPDATE attempts SET status='unknown', detail=? WHERE id=?",
                              (core.canon({"reason": "process ended while running",
                                           "reconciled_at": self.clock.now()}), a["id"]))
            self.append("recovery", "kernel", "model_inference",
                        {"attempt_id": a["id"], "resolution": "unknown"})
            out["unknown_attempts"].append(a["id"])
        for r in self.conn.execute("SELECT * FROM reservations WHERE status='held'").fetchall():
            out["stale_reservations"].append(r["id"])
        return out

    def close(self) -> None:
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        self.conn.close()


def _split_sql(ddl: str) -> list[str]:
    """Split on semicolons outside string literals and outside `--` comments.

    A naive split breaks on a semicolon inside a comment, which turns the rest
    of that comment into a bogus statement -- the schema then fails with a
    syntax error near whatever word followed the semicolon.
    """
    out, buf = [], []
    i, n = 0, len(ddl)
    in_str = False
    while i < n:
        ch = ddl[i]
        nxt = ddl[i + 1] if i + 1 < n else ""
        if in_str:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":          # escaped quote
                    buf.append(nxt)
                    i += 2
                    continue
                in_str = False
            i += 1
            continue
        if ch == "-" and nxt == "-":
            while i < n and ddl[i] != "\n":
                buf.append(ddl[i])
                i += 1
            continue
        if ch == "'":
            in_str = True
            buf.append(ch)
            i += 1
            continue
        if ch == ";":
            s = "".join(buf).strip()
            if s:
                out.append(s)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out
