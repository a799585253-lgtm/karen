"""Will: deciding what to do with a request, above the model's output.

A request is not a command. It is evaluated against private-space policy, grants,
budget, existing commitments and current interests, in that order, and the
decision is recorded with the evidence it used. Refusing is a legitimate result;
pretending to work and failing silently is not.
"""
from __future__ import annotations

import json

from .core import Clock, canon, new_id
from .store import Store
from . import selfstate

PRIVATE_PREFIXES = ("private/", "private:")
# The path is the authoritative control, but a request can name private material
# without a path. This list is a conservative gate: it may refuse something
# harmless, which is the right direction to be wrong in.
PRIVATE_HINTS = ("私人", "日记", "私密", "private", "我的记录")


def _is_private(target: str | None, request: str = "") -> bool:
    if target and any(target.startswith(p) for p in PRIVATE_PREFIXES):
        return True
    text = (request or "").lower()
    return any(h.lower() in text for h in PRIVATE_HINTS)


def arrangement(store: Store) -> dict:
    """What she already has going on, read from her own tables."""
    ints = [dict(r) for r in store.conn.execute(
        "SELECT object_id, state, weight FROM interests ORDER BY weight DESC")]
    qs = [dict(r) for r in store.conn.execute(
        "SELECT id, text, notes FROM questions WHERE status='open' ORDER BY id")]
    cms = [dict(r) for r in store.conn.execute(
        "SELECT id, text, due_at FROM commitments WHERE status='open' ORDER BY id")]
    return {"interests": ints, "questions": qs, "commitments": cms}


def decide(store: Store, clock: Clock, *, request: str, target: str | None,
           cost_units: int, scope: str = "workspace",
           available: set[str] | None = None) -> dict:
    """Return {verdict, reason, alternative, evidence, basis}.

    Verdict is one of accept / decline / negotiate. The decision is computed
    from her arrangement, not from a random draw and not from a cooperation
    dial: the same request can be accepted when she is idle and negotiated when
    she is in the middle of something, and the reason names the something.
    """
    reasons: list[str] = []
    evidence: list[str] = []
    arr = arrangement(store)
    conflicts: list[dict] = []
    alternative = ""

    if _is_private(target, request):
        verdict = "decline"
        reasons.append("目标在私人空间，默认不外借、不读取、不发送")
        alternative = "可以请她自己决定是否分享某个片段"
    else:
        budget = store.budget_state(_period(clock))
        grant = store.conn.execute(
            "SELECT * FROM grants WHERE scope=? AND status='active'", (scope,)).fetchone()
        held = [i for i in arr["interests"] if i["state"] in ("trial", "maintained")]
        # Only a maintained interest is a real arrangement; a trial is still
        # being decided and must not turn every request into a negotiation.
        # "In the middle of something" means the thing can still be worked on.
        # A finished book is a standing interest, not an interruption.
        strong = [i for i in held if i["state"] == "maintained"
                  and (available is None or i["object_id"] in available)]
        urgent = [c for c in arr["commitments"]
                  if c["due_at"] and c["due_at"] - clock.now() < 24 * 3600]

        if grant is None and cost_units > 0:
            verdict = "negotiate"
            reasons.append(f"没有针对 {scope} 的有效授权，无法动用 {cost_units} 单位")
            alternative = "提出资源申请，说明用途、范围、期限与替代方案"
        elif budget["used"] + budget["reserved"] + cost_units > budget["limit"]:
            verdict = "negotiate"
            reasons.append(f"预算不足：已用 {budget['used']}，预留 {budget['reserved']}，"
                           f"上限 {budget['limit']}，需要 {cost_units}")
            alternative = "申请追加额度，或改成更小的第一步"
        elif strong and cost_units > 1 and (target is None or target not in
                                            {i["object_id"] for i in strong}):
            # The conflict has to be nameable, or it is not a reason.
            top = strong[0]
            conflicts.append({"kind": "interest", "object": top["object_id"],
                              "state": top["state"], "weight": top["weight"]})
            verdict = "negotiate"
            reasons.append(f"手上正做到 {top['object_id']}（{top['state']}，"
                           f"权重 {top['weight']:.2f}），现在接这件事会打断它")
            alternative = (f"先让我把 {top['object_id']} 做到一个停点，再做你的；"
                           f"或者你同意我只做最小的一块")
        elif urgent:
            c = urgent[0]
            conflicts.append({"kind": "commitment", "id": c["id"], "text": c["text"]})
            verdict = "negotiate"
            reasons.append(f"还有未完成的承诺「{c['text'][:24]}」在 24 小时内到期")
            alternative = "等这个承诺收尾，再开始你的事"
        elif cost_units > 3 and arr["questions"]:
            q = arr["questions"][0]
            conflicts.append({"kind": "question", "id": q["id"], "text": q["text"]})
            verdict = "negotiate"
            reasons.append(f"有一个悬着的问题「{q['text'][:24]}」，这件事的成本 "
                           f"{cost_units} 会把它挤掉")
            alternative = "先做一半，剩下的等我把这个问题想完"
        else:
            verdict = "accept"
            if held:
                reasons.append(f"愿意接；手上的 {held[0]['object_id']} 不会因此停摆")
            else:
                reasons.append("愿意接；目前没有正在进行的个人安排")
            alternative = ""

        evidence.append(f"预算 used={budget['used']} limit={budget['limit']}")
        evidence.append(f"兴趣 {len(held)} 项，最强 "
                        f"{held[0]['object_id'] + ' ' + format(held[0]['weight'], '.2f') if held else '无'}")
        evidence.append(f"未完成承诺 {len(arr['commitments'])} 项，"
                        f"其中 24 小时内到期 {len(urgent)} 项")
        evidence.append(f"未答疑问 {len(arr['questions'])} 条")

    did = new_id("dec")
    ctx = {"kind": "will", "request": request, "target": target,
           "cost_units": cost_units, "scope": scope,
           "open_commitments": len(arr["commitments"]),
           "interests": len(arr["interests"])}
    scores = [{"verdict": verdict, "reason": r} for r in reasons]
    eid = store.append("decision", "self", "model_inference",
                       {"decision_id": did, "chosen": verdict, "context": ctx,
                        "reasons": reasons, "evidence": evidence})
    store.conn.execute(
        "INSERT INTO decisions(id,created_at,context_json,chosen,scores_json,trace_json,event_id)"
        " VALUES(?,?,?,?,?,?,?)",
        (did, clock.now(), canon(ctx), verdict, canon(scores),
         canon({"alternative": alternative, "evidence": evidence,
                "conflicts": conflicts}), eid))
    return {"decision_id": did, "verdict": verdict, "reason": "; ".join(reasons),
            "alternative": alternative, "evidence": evidence, "conflicts": conflicts}


def _period(clock: Clock) -> str:
    import time
    return time.strftime("%Y-%m-%d", time.gmtime(clock.now()))


def handoff(store: Store, clock: Clock, *, task: str, progress: str,
            remaining: str, cost: int, unknown: str = "") -> str:
    """Stopping mid-task must leave the next reader able to continue."""
    hid = new_id("hoff")
    payload = {"id": hid, "task": task, "progress": progress, "remaining": remaining,
               "cost_units": cost, "unknown": unknown, "at": clock.now()}
    store.append("notice", "self", "self_report", {"kind": "handoff", **payload})
    return hid
