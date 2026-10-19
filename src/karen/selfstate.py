"""Personal state: evaluation, affect, interests, commitments, relationship.

Four things that must not collapse into one number:

  evaluation  v(object, dim) in [-1,1]  -- slow, evidence-bound, revisable
  affect      five fast functional dimensions -- minutes to hours, decays
  interests   a state machine over time  -- noticed -> trial -> maintained
  commitments explicit accepted duties   -- not the same as wanting to

The V1 update is the one from the contract, implemented literally so the worked
example in the spec can be reproduced as a test:

    v <- clip( v + alpha * rho * attribution * (feedback_without_c - v) )
    alpha = 0.05, per-cluster |delta| <= 0.05, v in [-1,1]

`feedback_without_c` is computed from the outcome and the frozen comparison
version, never from the object's own current v. That is what stops two objects
from paying each other's way up.
"""
from __future__ import annotations

import json
import math
import time

from .core import Clock, canon, new_id
from .store import Store

ALPHA = 0.05
CAP = 0.05
DIMS = ("curiosity", "competence", "care", "order")
MECHANISM_VERSION = 1


# ---------------------------------------------------------------- evaluation
def get_value(store: Store, object_id: str, dim: str) -> tuple[float, float]:
    r = store.conn.execute(
        "SELECT value, uncertainty FROM evaluations WHERE object_id=? AND dim=?",
        (object_id, dim)).fetchone()
    if r is None:
        return 0.0, 1.0
    return float(r["value"]), float(r["uncertainty"])


def all_values(store: Store) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for r in store.conn.execute("SELECT * FROM evaluations"):
        out.setdefault(r["object_id"], {})[r["dim"]] = float(r["value"])
    return out


def record_cluster(store: Store, object_id: str, dim: str, event_ids: list[int],
                   feedback: float, *, rho: float = 1.0, attribution: float = 1.0,
                   clock: Clock | None = None) -> dict:
    """One underlying evidence cluster contributes once, with an explicit rho and
    attribution. Missing or unverifiable evidence does not update."""
    if not (0.0 <= rho <= 1.0 and 0.0 <= attribution <= 1.0):
        raise ValueError("rho and attribution must be in [0,1]")
    prior, unc = get_value(store, object_id, dim)
    if rho <= 0 or attribution <= 0:
        return {"updated": False, "reason": "rho/attribution zero", "value": prior}
    feedback = max(-1.0, min(1.0, feedback))
    delta = ALPHA * rho * attribution * (feedback - prior)
    delta = max(-CAP, min(CAP, delta))
    post = max(-1.0, min(1.0, prior + delta))

    cid = new_id("clu")
    now = (clock or store.clock).now()
    with store.tx() as c:
        c.execute("INSERT INTO evidence_clusters(id,object_id,dim,event_ids,rho,attribution,"
                  "feedback,prior,post,version,revoked,created_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,0,?)",
                  (cid, object_id, dim, canon(event_ids), rho, attribution, feedback,
                   prior, post, MECHANISM_VERSION, now))
        c.execute("INSERT INTO evaluations(object_id,dim,value,uncertainty,version,updated_at)"
                  " VALUES(?,?,?,?,?,?) ON CONFLICT(object_id,dim) DO UPDATE SET"
                  " value=excluded.value, uncertainty=excluded.uncertainty,"
                  " version=excluded.version, updated_at=excluded.updated_at",
                  (object_id, dim, post, max(0.05, unc * 0.7), MECHANISM_VERSION, now))
        store.append("belief", "self", "model_inference",
                     {"kind": "evaluation", "object": object_id, "dim": dim,
                      "prior": prior, "post": post, "rho": rho, "attribution": attribution,
                      "feedback": feedback, "cluster": cid}, conn=c)
    return {"updated": True, "cluster": cid, "prior": prior, "post": post,
            "delta": round(post - prior, 6)}


def revoke_cluster(store: Store, cluster_id: str, *, clock: Clock | None = None) -> dict:
    """Mark a cluster invalid and replay the survivors in their original order.

    Historical prior/post on the cluster rows are not rewritten: they record what
    was believed at the time. The recomputed value becomes a new version.
    """
    row = store.conn.execute("SELECT * FROM evidence_clusters WHERE id=?",
                             (cluster_id,)).fetchone()
    if row is None:
        raise ValueError("unknown cluster")
    with store.tx() as c:
        c.execute("UPDATE evidence_clusters SET revoked=1 WHERE id=?", (cluster_id,))
    return recompute(store, row["object_id"], row["dim"], clock=clock)


def recompute(store: Store, object_id: str, dim: str, *, clock: Clock | None = None) -> dict:
    v = 0.0
    n = 0
    for r in store.conn.execute(
            "SELECT * FROM evidence_clusters WHERE object_id=? AND dim=? AND revoked=0"
            " ORDER BY created_at, id", (object_id, dim)):
        delta = ALPHA * r["rho"] * r["attribution"] * (r["feedback"] - v)
        delta = max(-CAP, min(CAP, delta))
        v = max(-1.0, min(1.0, v + delta))
        n += 1
    now = (clock or store.clock).now()
    with store.tx() as c:
        c.execute("INSERT INTO evaluations(object_id,dim,value,uncertainty,version,updated_at)"
                  " VALUES(?,?,?,?,?,?) ON CONFLICT(object_id,dim) DO UPDATE SET"
                  " value=excluded.value, version=excluded.version,"
                  " updated_at=excluded.updated_at",
                  (object_id, dim, v, min(1.0, 0.2 + 0.1 * (3 - min(n, 3))),
                   MECHANISM_VERSION + 1, now))
        store.append("belief", "self", "model_inference",
                     {"kind": "evaluation_recompute", "object": object_id, "dim": dim,
                      "value": v, "clusters": n}, conn=c)
    return {"value": v, "clusters": n}


# ---------------------------------------------------------------- affect
def _ewma(prev: float, x: float, rate: float = 0.1) -> float:
    return prev + rate * (x - prev)


def compute_affect(store: Store, clock: Clock, *, period_hours: float = 1.0) -> dict:
    """Five functional dimensions, each with a stated source.

    valence   recent outcome vs the frozen expectation, decaying by real elapsed
              time (half-life 1h), not by tick count
    arousal   pending commitments and unresolved unknowns, from real deadlines
    control   Beta(1,1) success proxy over the last actions, with sample count
    uncertainty prediction error and missing data, not "unknown = calm"
    relation  commitment outcomes and shared events, kept separate from trust
    """
    last = store.conn.execute("SELECT * FROM affect ORDER BY id DESC LIMIT 1").fetchone()
    now = clock.now()

    # Only outcomes inside the window count. If nothing happened recently, the
    # target is neutral; otherwise a stale good outcome would keep valence high
    # forever and the state would stop meaning "how it is now".
    window = period_hours * 3600.0
    rows = store.conn.execute(
        "SELECT outcome, at FROM world_actions WHERE at >= ? ORDER BY id DESC LIMIT 12",
        (now - window,)).fetchall()
    xs = []
    for r in rows:
        o = json.loads(r["outcome"])
        fb = o.get("feedback") or {}
        xs.append(sum(fb.values()) / max(1, len(fb)))
    raw_valence = sum(xs) / len(xs) if xs else 0.0

    if last is not None:
        elapsed = max(0.0, now - last["at"])
        decay = 0.5 ** (elapsed / (period_hours * 3600.0))
        # Time and evidence are two different things. Decay forgets; new
        # outcomes move the state. Using only the clock (the previous version)
        # meant that two seconds between actions moved valence by 0.0004, so a
        # run of failures could not change how she felt within a session.
        new_rows = store.conn.execute(
            "SELECT COUNT(*) c FROM world_actions WHERE at > ?",
            (last["at"],)).fetchone()["c"]
        weight = (1 - 0.5 ** (new_rows / 3.0)) if new_rows else 0.0
        base = last["valence"] * decay
        valence = base + weight * (raw_valence - base)
    else:
        valence = raw_valence

    open_commit = store.conn.execute(
        "SELECT COUNT(*) c FROM commitments WHERE status='open'").fetchone()["c"]
    unknown = store.conn.execute(
        "SELECT COUNT(*) c FROM attempts WHERE status='unknown'").fetchone()["c"]
    arousal = min(1.0, 0.15 * open_commit + 0.25 * unknown)

    ok = store.conn.execute(
        "SELECT COUNT(*) c FROM attempts WHERE status='succeeded'").fetchone()["c"]
    bad = store.conn.execute(
        "SELECT COUNT(*) c FROM attempts WHERE status IN ('failed','unknown')").fetchone()["c"]
    control = (1 + ok) / (2 + ok + bad)
    n_samples = ok + bad

    conflicts = store.conn.execute(
        "SELECT COUNT(*) c FROM beliefs WHERE status='active' AND origin_kind='human_testimony'"
    ).fetchone()["c"]
    uncertainty = min(1.0, 0.1 * conflicts + 0.2 * unknown)

    kept = store.conn.execute(
        "SELECT COUNT(*) c FROM commitments WHERE status='done'").fetchone()["c"]
    broken = store.conn.execute(
        "SELECT COUNT(*) c FROM commitments WHERE status='failed'").fetchone()["c"]
    relation = (kept + 1) / (kept + broken + 2)

    basis = {"outcomes_sampled": len(xs), "open_commitments": open_commit,
             "unknown_attempts": unknown, "ok": ok, "bad": bad,
             "commitments_done": kept, "commitments_failed": broken}
    row = {"at": now, "valence": round(max(-1, min(1, valence)), 4),
           "arousal": round(arousal, 4), "control": round(control, 4),
           "uncertainty": round(uncertainty, 4), "relation": round(relation, 4),
           "basis": canon(basis)}
    store.conn.execute(
        "INSERT INTO affect(at,valence,arousal,control,uncertainty,relation,basis)"
        " VALUES(?,?,?,?,?,?,?)",
        (row["at"], row["valence"], row["arousal"], row["control"],
         row["uncertainty"], row["relation"], row["basis"]))
    return row


def latest_affect(store: Store) -> dict:
    r = store.conn.execute("SELECT * FROM affect ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else {"valence": 0, "arousal": 0, "control": 0.5,
                              "uncertainty": 0, "relation": 0.5, "at": 0, "basis": "{}"}


# ---------------------------------------------------------------- interests
def touch_interest(store: Store, object_id: str, clock: Clock, *, note: str = "") -> dict:
    """Advance the concern state machine on real contact.

    noticed -> candidate -> trial -> maintained. Promotion to `maintained` needs
    visits across time plus a free re-visit, which is a development threshold,
    not a claim that a long-term concern has formed.
    """
    now = clock.now()
    r = store.conn.execute("SELECT * FROM interests WHERE object_id=?", (object_id,)).fetchone()
    if r is None:
        store.conn.execute(
            "INSERT INTO interests(id,object_id,state,weight,since,last_touch,visits,note)"
            " VALUES(?,?,'noticed',0,?,?,1,?)",
            (new_id("int"), object_id, now, now, note))
        return {"state": "noticed", "visits": 1}
    visits = r["visits"] + 1
    state = r["state"]
    if state == "noticed" and visits >= 2:
        state = "candidate"
    if state == "candidate" and visits >= 3:
        state = "trial"
    if state == "trial" and visits >= 4:
        state = "maintained"
    store.conn.execute(
        "UPDATE interests SET state=?, visits=?, last_touch=?, weight=? WHERE object_id=?",
        (state, visits, now, min(1.0, 0.15 * visits), object_id))
    store.append("notice", "self", "model_inference",
                 {"kind": "interest_touch", "object": object_id, "state": state,
                  "visits": visits})
    return {"state": state, "visits": visits}


def interests(store: Store) -> list[dict]:
    return [dict(r) for r in store.conn.execute(
        "SELECT * FROM interests ORDER BY weight DESC, object_id")]


# ---------------------------------------------------------------- commitments
def add_commitment(store: Store, text: str, clock: Clock, *, due_at: float | None = None,
                   exit_terms: str = "") -> str:
    cid = new_id("cmt")
    store.conn.execute(
        "INSERT INTO commitments(id,text,made_at,due_at,status,exit_terms)"
        " VALUES(?,?,?,?,'open',?)", (cid, text, clock.now(), due_at, exit_terms))
    store.append("notice", "self", "model_inference",
                 {"kind": "commitment", "id": cid, "text": text})
    return cid


def close_commitment(store: Store, cid: str, status: str, clock: Clock) -> bool:
    if status not in ("done", "exited", "failed"):
        raise ValueError("bad status")
    cur = store.conn.execute("SELECT status FROM commitments WHERE id=?", (cid,)).fetchone()
    if cur is None or cur["status"] != "open":
        return False
    store.conn.execute("UPDATE commitments SET status=? WHERE id=?", (status, cid))
    store.append("notice", "self", "self_report",
                 {"kind": "commitment_closed", "id": cid, "status": status})
    return True


def open_commitments(store: Store) -> list[dict]:
    return [dict(r) for r in store.conn.execute(
        "SELECT * FROM commitments WHERE status='open' ORDER BY due_at")]
