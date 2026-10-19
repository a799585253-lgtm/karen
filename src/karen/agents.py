"""External capability: delegation and acceptance.

Two rules from the contract that this module enforces:

  * an agent's self-report is not acceptance. A delegation is accepted only if
    the artifact exists, hashes to what the agent claims, and passes a check that
    is written before the delegation starts.
  * a failed attempt updates the capability profile. Failure is data, not a
    reason to retry the same thing forever.
"""
from __future__ import annotations

import json
import os

from .core import Clock, SandboxViolation, canon, new_id, sha256_bytes
from .store import Store
from .workspace import Workspace


class ScriptedAgent:
    """A stand-in for an external worker. It is deliberately fallible.

    `mode` selects the failure: "ok" produces the artifact, "wrong_digest"
    writes different content than it reports, "no_artifact" claims success and
    writes nothing.
    """

    def __init__(self, name: str, mode: str = "ok"):
        self.name = name
        self.mode = mode

    def run(self, ws: Workspace, task: dict) -> dict:
        target = task["target"]
        body = task["content"]
        if self.mode == "no_artifact":
            return {"claimed": True, "path": target, "sha256": sha256_bytes(body.encode()),
                    "note": "agent says it wrote the file"}
        if self.mode == "wrong_digest":
            ws.execute("write", target, {"content": "stale draft"},
                       intent_key=f"agent:{self.name}:{new_id('x')}")
            return {"claimed": True, "path": target,
                    "sha256": sha256_bytes(body.encode()), "note": "digest of intended text"}
        r = ws.execute("write", target, {"content": body},
                       intent_key=f"agent:{self.name}:{new_id('x')}")
        return {"claimed": True, "path": target, "sha256": r["artifact"]["sha256"],
                "note": "wrote and read back"}


def register(store: Store, name: str, kind: str, declared: dict | None = None) -> None:
    store.conn.execute(
        "INSERT INTO capabilities(name,kind,declared) VALUES(?,?,?)"
        " ON CONFLICT(name) DO UPDATE SET kind=excluded.kind, declared=excluded.declared",
        (name, kind, canon(declared or {})))


def profile(store: Store) -> list[dict]:
    return [dict(r) for r in store.conn.execute(
        "SELECT * FROM capabilities ORDER BY name")]


def _bump(store: Store, name: str, ok: bool, err: str | None = None) -> None:
    col = "ok" if ok else "fail"
    store.conn.execute(
        f"UPDATE capabilities SET {col}={col}+1, last_error=?, checked_at=? WHERE name=?",
        (err, store.clock.now(), name))


def delegate(store: Store, ws: Workspace, clock: Clock, *, task: str, agent: ScriptedAgent,
             target: str, content: str, check) -> dict:
    """`check(path, bytes)` is the completion test, written by the caller before
    the delegation starts. It returns (ok, detail)."""
    did = new_id("dlg")
    store.conn.execute(
        "INSERT INTO delegations(id,task,agent,status,created_at) VALUES(?,?,?,'running',?)",
        (did, task, agent.name, clock.now()))
    store.append("notice", "self", "model_inference",
                 {"kind": "delegation_started", "id": did, "agent": agent.name,
                  "task": task})
    try:
        claim = agent.run(ws, {"target": target, "content": content})
    except Exception as e:                                     # noqa: BLE001
        _bump(store, agent.name, False, f"{type(e).__name__}: {e}")
        store.conn.execute("UPDATE delegations SET status='rejected', verdict=?,"
                           " ended_at=? WHERE id=?",
                           (f"agent raised {type(e).__name__}", clock.now(), did))
        return {"id": did, "accepted": False, "reason": f"agent raised {type(e).__name__}"}

    path = os.path.join(ws.root, target)
    verdicts = []
    if not os.path.exists(path):
        verdicts.append(("artifact_missing", "代理声称成功，但文件不存在"))
    else:
        data = open(path, "rb").read()
        actual = sha256_bytes(data)
        if actual != claim.get("sha256"):
            verdicts.append(("digest_mismatch",
                             f"代理报告的摘要 {claim.get('sha256','')[:12]}… "
                             f"与磁盘 {actual[:12]}… 不一致"))
        ok, detail = check(path, data)
        if not ok:
            verdicts.append(("check_failed", detail))

    accepted = not verdicts
    status = "accepted" if accepted else "rejected"
    with store.tx() as c:
        c.execute("UPDATE delegations SET status=?, artifact=?, verdict=?, ended_at=?"
                  " WHERE id=?",
                  (status, claim.get("sha256"), canon(verdicts), clock.now(), did))
    _bump(store, agent.name, accepted, None if accepted else verdicts[0][0])
    store.append("observation" if accepted else "notice", "self",
                 "external_observation" if accepted else "model_inference",
                 {"kind": "delegation_finished", "id": did, "accepted": accepted,
                  "verdicts": verdicts})
    return {"id": did, "accepted": accepted, "claimed": claim,
            "verdicts": verdicts, "status": status}


def history(store: Store) -> list[dict]:
    return [dict(r) for r in store.conn.execute(
        "SELECT * FROM delegations ORDER BY created_at")]
