"""Persistent jobs with leases, and the idle rule.

A tick claims a job by id inside a transaction and takes a lease. It never
sweeps "everything due before now", because that is how a restart runs the same
job twice. A job whose lease expired is recovered, not assumed complete.

Idle means idle: with no job due, a tick produces no model call and no event
that could be mistaken for an experience.
"""
from __future__ import annotations

from .core import Clock, canon, new_id
from .store import Store

LEASE_SECONDS = 30.0


def enqueue(store: Store, kind: str, due_at: float, payload: dict | None = None) -> str:
    jid = new_id("job")
    store.conn.execute(
        "INSERT INTO jobs(id,kind,due_at,status,payload) VALUES(?,?,?,'pending',?)",
        (jid, kind, due_at, canon(payload or {})))
    store.append("notice", "self", "model_inference",
                 {"kind": "job_enqueued", "job": jid, "at_due": due_at})
    return jid


def claim(store: Store, clock: Clock, owner: str) -> dict | None:
    """Claim exactly one due job, transactionally."""
    now = clock.now()
    with store.tx() as c:
        row = c.execute(
            "SELECT * FROM jobs WHERE status='pending' AND due_at<=?"
            " ORDER BY due_at LIMIT 1", (now,)).fetchone()
        if row is None:
            return None
        c.execute("UPDATE jobs SET status='running', lease_owner=?, lease_until=?,"
                  " attempts=attempts+1 WHERE id=?",
                  (owner, now + LEASE_SECONDS, row["id"]))
        store.append("notice", "self", "model_inference",
                     {"kind": "job_claimed", "job": row["id"], "owner": owner}, conn=c)
        return {"id": row["id"], "kind": row["kind"], "payload": row["payload"],
                "attempts": row["attempts"] + 1}


def finish(store: Store, clock: Clock, job_id: str, *, ok: bool, detail: str = "") -> None:
    with store.tx() as c:
        c.execute("UPDATE jobs SET status=?, lease_owner=NULL, lease_until=NULL,"
                  " last_error=? WHERE id=?",
                  ("done" if ok else "failed", None if ok else detail, job_id))
        store.append("notice", "self", "model_inference",
                     {"kind": "job_finished", "job": job_id, "ok": ok,
                      "detail": detail[:200]}, conn=c)


def recover(store: Store, clock: Clock) -> list[str]:
    """A running job with an expired lease was interrupted. Put it back to
    pending once; do not assume it completed."""
    now = clock.now()
    out = []
    for r in store.conn.execute(
            "SELECT * FROM jobs WHERE status='running' AND lease_until IS NOT NULL"
            " AND lease_until < ?", (now,)).fetchall():
        store.conn.execute("UPDATE jobs SET status='pending', lease_owner=NULL,"
                           " lease_until=NULL WHERE id=?", (r["id"],))
        store.append("recovery", "kernel", "model_inference",
                     {"job": r["id"], "resolution": "lease expired, requeued"})
        out.append(r["id"])
    return out


def due_count(store: Store, clock: Clock) -> int:
    return int(store.conn.execute(
        "SELECT COUNT(*) c FROM jobs WHERE status='pending' AND due_at<=?",
        (clock.now(),)).fetchone()["c"])


def tick(store: Store, clock: Clock, owner: str, handlers: dict) -> dict:
    """Run at most one due job. With none due, nothing happens at all."""
    recover(store, clock)
    job = claim(store, clock, owner)
    if job is None:
        return {"ran": False, "reason": "no job due", "model_calls": 0, "events": 0}
    fn = handlers.get(job["kind"])
    if fn is None:
        finish(store, clock, job["id"], ok=False, detail=f"no handler for {job['kind']}")
        return {"ran": True, "job": job["id"], "ok": False, "reason": "unhandled"}
    try:
        detail = fn(job)
        finish(store, clock, job["id"], ok=True, detail=str(detail)[:200])
        return {"ran": True, "job": job["id"], "ok": True, "detail": detail}
    except Exception as e:                                    # noqa: BLE001
        finish(store, clock, job["id"], ok=False, detail=f"{type(e).__name__}: {e}")
        return {"ran": True, "job": job["id"], "ok": False, "detail": str(e)[:200]}
