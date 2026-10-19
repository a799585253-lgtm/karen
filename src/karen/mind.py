"""The model as the thing that chooses, not the thing that decorates.

The runtime computes a real candidate set from the world's actual state (the
plant is dry, the book has unread pages, the puzzle is unsolved). The model's
job is to pick one and say why. It cannot invent an action that is not in the
list: an id outside the candidate set is an invalid answer, recorded as such,
and the deterministic order stands in for that turn.

That boundary is the point. A model that could name any action would make every
run unauditable; a model that only ranks a known set can be compared against the
deterministic baseline turn by turn.
"""
from __future__ import annotations

import json
import re

from . import metering
from .core import Unauthorized


def _recent(store, limit: int = 3) -> list[dict]:
    rows = store.conn.execute(
        "SELECT payload FROM events WHERE kind='observation' AND producer='world'"
        " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in reversed(rows):
        p = json.loads(r["payload"])
        out.append({"object": p.get("object"), "action": p.get("action"),
                    "text": (p.get("text") or "")[:80]})
    return out


ALIASES = {"book_field": ("潮汐", "书"), "book_letters": ("信", "书"),
           "plant_mint": ("薄荷", "植物", "浇水"), "puzzle_ring": ("拼图", "环"),
           "notebook": ("笔记",), "shelf": ("书架",), "__rest__": ("休息",),
           "question": ("问题", "疑问")}


def rationale_matches(why: str, cand: dict) -> bool:
    """Does the stated reason even mention what was chosen?

    A reason that names something else is post-hoc narration. Recording the
    mismatch is cheaper and more honest than trying to police the wording.
    """
    why = why or ""
    if cand["kind"] == "rest":
        return any(w in why for w in ("休息", "不做", "停", "没有必要", "不值得"))
    if cand["object"].startswith("question:"):
        return any(w in why for w in ALIASES["question"]) or "信" in why
    key = cand["object"]
    names = ALIASES.get(key, ())
    return key in why or any(n in why for n in names)


def _label(c: dict) -> str:
    if c["kind"] == "rest":
        return "不做任何事，休息"
    if c["kind"] == "question":
        return f"继续想一个还没答案的问题：{c.get('text', '')[:30]}"
    return f"{c['object']} · {c['action']}"


def build_prompt(cands: list[dict], affect: dict, recent: list[dict], *,
                 top_k: int = 6) -> str:
    lines = [
        "你在一个受限的房间里生活。房间里有几样东西，每样都只有有限种动作。",
        "",
        "你现在可以做的事：",
    ]
    for i, c in enumerate(cands, 1):
        if c["kind"] == "rest":
            lines.append(f"{i}. {_label(c)}")
            continue
        lines.append(
            f"{i}. {_label(c)}　"
            f"预期信息量 {c['information']:.2f}　"
            f"这类事过去的结果 {c['expected_outcome']:+.2f}　"
            f"你对它的评价 {c['v']:+.2f}")
    lines += [
        "",
        f"你此刻的状态：效价 {affect['valence']:+.2f}，唤醒 {affect['arousal']:.2f}，"
        f"可控 {affect['control']:.2f}，不确定 {affect['uncertainty']:.2f}。",
    ]
    if recent:
        lines.append("刚才发生的事：")
        for r in recent:
            lines.append(f"- 你对 {r['object']} 做了 {r['action']}：{r['text']}")
    lines += [
        "",
        "选一件你现在真要去做的事，或者选择休息。只回答一个 JSON 对象，不要别的话：",
        '{"choice": <上面列表里的序号>, "why": "<一句话，说明你为什么选它>",'
        ' "text": "<只有当你选的是“继续想一个问题”时，写上你想到的内容，不超过 200 字>"}',
    ]
    return "\n".join(lines)


def parse(text: str, cands: list[dict], *, top_k: int = 6) -> dict:
    """Strict: an unlisted choice is invalid, never silently remapped."""
    if not text:
        return {"valid": False, "reason": "空回复"}
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {"valid": False, "reason": "没有 JSON 对象"}
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        return {"valid": False, "reason": f"JSON 解析失败: {e.msg}"}
    if not isinstance(obj, dict) or "choice" not in obj:
        return {"valid": False, "reason": "缺少 choice 字段"}
    try:
        idx = int(obj["choice"])
    except (TypeError, ValueError):
        return {"valid": False, "reason": f"choice 不是序号: {obj['choice']!r}"}
    if not 1 <= idx <= min(top_k, len(cands)):
        return {"valid": False, "reason": f"序号 {idx} 不在候选范围内"}
    why = str(obj.get("why") or "").strip()
    if not why:
        return {"valid": False, "reason": "没有给出理由"}
    text = str(obj.get("text") or "").strip()
    cand = cands[idx - 1]
    if cand["kind"] == "question" and not text:
        return {"valid": False, "reason": "选了继续想问题，但没有写下内容"}
    return {"valid": True, "index": idx, "candidate": cand, "why": why[:300],
            "text": text[:400]}


class LiveMind:
    """Chooses among real candidates using the metered gateway."""

    def __init__(self, rt, cfg: dict, key: str):
        self.rt = rt
        self.cfg = cfg
        self.key = key
        self.top_k = int(cfg.get("top_k", 6))

    def choose(self, cands: list[dict]) -> dict:
        from . import selfstate
        affect = selfstate.latest_affect(self.rt.store)
        shown = list(cands[:self.top_k])
        if not any(c["kind"] == "rest" for c in shown):
            rest = next((c for c in cands if c["kind"] == "rest"), None)
            if rest is not None:
                shown.append(rest)
        prompt = build_prompt(shown, affect, _recent(self.rt.store))
        res = metering.call(self.rt.store, self.rt.clock, self.cfg, prompt, self.key)
        out = parse(res["text"], shown)
        out.update({"prompt_tokens": res["in_tokens"], "output_tokens": res["out_tokens"],
                    "cost_fen": res["cost_fen"], "status": res["status"],
                    "error": res.get("error"), "raw": (res.get("text") or "")[:600]})
        chosen = out.get("candidate") if out["valid"] else None
        matches = rationale_matches(out.get("why", ""), chosen) if chosen else None
        self.rt.store.append(
            "decision", "mind", "model_inference",
            {"kind": "choose_activity", "valid": out["valid"],
             "rationale_matches_action": matches,
             "choice": out.get("candidate", {}).get("object") if out["valid"] else None,
             "action": out.get("candidate", {}).get("action") if out["valid"] else None,
             "why": out.get("why"), "reject_reason": out.get("reason"),
             "text": out.get("text"),
             "model": self.cfg["model"], "in_tokens": res["in_tokens"],
             "candidates": [f"{c['object']}.{c['action']}" for c in shown],
             "out_tokens": res["out_tokens"]})
        return out


def open_mind(rt, config_path: str) -> LiveMind:
    import os
    cfg = metering.load_config(config_path)
    key_env = cfg["api_key_env"]
    key = os.environ.get(key_env)
    if not key:
        raise Unauthorized(f"环境变量 {key_env} 未设置")
    return LiveMind(rt, cfg, key)
