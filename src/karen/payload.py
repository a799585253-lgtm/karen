"""外发载荷政策：什么可以离开这台机器，以及最多带多少。

这是「连续相处」新增外传的唯一入口。它把每一段内容标上类别，先过滤私人内容，
再按上限截断，最后给出可预览的清单。没有经过这里的文本不会进入模型请求。

类别：

- ``current_user``   用户当前这一句（唯一必须的输入）
- ``recent_turns``   最近若干轮对话（有界，私人条目不进）
- ``activity_digest`` 她最近真实做过的动作（来自 world_actions，不编造）
- ``room_state``     合成房间对象的可观测字段
- ``kernel``         内核算出的判断（意愿结论、核对结论）

政策默认保守：不读文件、不读账本、不读其他应用、不读日记正文。
"""
from __future__ import annotations

import hashlib
import json

DEFAULT_POLICY = {
    "max_messages": 8,      # 最近对话条数上限（一问一答算两条）
    "max_activity": 4,      # 最近动作条数上限
    "max_chars": 2600,      # 数据块总字符上限（不含固定指令）
    "allow_turns": True,
    "allow_activity": True,
    "allow_room": True,
}

ROOM_FIELDS = ("moisture", "read", "pages", "solved", "arranged")


def _private(payload: dict) -> bool:
    """保守判定：任何显式标记都当作私人，宁可不发。"""
    if not isinstance(payload, dict):
        return False
    if payload.get("private") is True or payload.get("shared") is False:
        return True
    if str(payload.get("visibility") or "").lower() == "private":
        return True
    if payload.get("space") in ("private", "个人"):
        return True
    return False


def recent_turns(store, limit: int = 8) -> list[dict]:
    """最近的对话，只要文本；私人条目不返回。"""
    rows = list(store.conn.execute(
        "SELECT id, kind, payload FROM events"
        " WHERE kind IN ('user_message','assistant_message')"
        " ORDER BY id DESC LIMIT ?", (limit * 2,)))
    out = []
    for r in reversed(rows):
        try:
            p = json.loads(r["payload"])
        except Exception:                                # noqa: BLE001
            continue
        text = (p.get("text") or "").strip()
        if not text or _private(p):
            continue
        out.append({"role": "user" if r["kind"] == "user_message" else "karen",
                    "text": text[:300], "event_id": r["id"],
                    "target": p.get("target")})
    return out[-limit:]


def activity_digest(store, limit: int = 4) -> list[str]:
    """她最近真的做过什么。没有记录就返回空，不补一句「大概在休息」。"""
    rows = list(store.conn.execute(
        "SELECT a.action, a.object_id, a.outcome, a.outcome_code, o.name"
        " FROM world_actions a LEFT JOIN world_objects o ON o.id = a.object_id"
        " ORDER BY a.id DESC LIMIT ?", (limit,)))
    out = []
    for r in reversed(rows):
        try:
            o = json.loads(r["outcome"] or "{}")
        except Exception:                                # noqa: BLE001
            o = {}
        text = (o.get("text") or "")[:80]
        code = r["outcome_code"] or ""
        out.append(f"- {r['name'] or r['object_id']}：{text}" + (f"（{code}）" if code else ""))
    return out


def room_state(store) -> list[str]:
    rows = list(store.conn.execute(
        "SELECT name, kind, state FROM world_objects ORDER BY id"))
    out = []
    for r in rows:
        try:
            st = json.loads(r["state"] or "{}")
        except Exception:                                # noqa: BLE001
            st = {}
        keep = [f"{k}={st[k]}" for k in ROOM_FIELDS if k in st]
        out.append(f"- {r['name']}（{r['kind']}）" + ("：" + "，".join(keep) if keep else ""))
    return out


INSTRUCTIONS = {
    "understand": (
        "把用户这句话拆成一个意图，不要执行，也不要回答内容。\n"
        "可选 intent：chat / work / correct / revoke / question。\n"
        "如果这句话是在解除一条已有的限制，用 revoke，不要用 correct。\n"
        "如果句子里有对过去的断言（例如「上次浇多了」），单独放进 claim。\n"
        "target 只能从给定对象列表里选，选不到就留空；action 同理。\n"
        "指代词（它、那个、这）结合最近对话理解；仍不确定就留空。\n"
        "只输出 JSON：{{\"intent\":\"...\",\"target\":\"...\",\"action\":\"...\","
        "\"content\":\"...\",\"claim\":\"...\",\"temporary\":false,"
        "\"understanding\":\"一句话复述\"}}"),
    "reply": (
        "你在回答用户。决定已经由你和内核作出，不能更改，只能把它说清楚。\n"
        "只使用下面给出的真实经历与核对结论；没写到的后果一律不许补充，"
        "没做过的事不许说做过。不确定就说不确定。\n"
        "用中文回答，不超过 120 字，不要使用「作为一个 AI」这类说法。"),
}


def build(store, text: str, *, kind: str = "understand", policy: dict | None = None,
          objects: str = "", actions: str = "", decision: str = "",
          evidence: str = "", understanding: str = "") -> dict:
    """组装一段可外发文本，并返回清单。不发送、不写库。"""
    pol = {**DEFAULT_POLICY, **(policy or {})}
    blocks: list[dict] = []
    budget = pol["max_chars"]

    def add(cls: str, body: str) -> None:
        nonlocal budget
        body = (body or "").strip()
        if not body or budget <= 0:
            return
        if len(body) > budget:
            body = body[:budget] + "…"
        budget -= len(body)
        blocks.append({"class": cls, "chars": len(body), "text": body})

    add("current_user", text[:400])

    if pol["allow_turns"]:
        turns = recent_turns(store, pol["max_messages"])
        if turns:
            add("recent_turns", "\n".join(
                f"{'用户' if t['role'] == 'user' else '凯伦'}：{t['text']}" for t in turns))

    if kind == "understand":
        if pol["allow_room"]:
            add("room_state", "\n".join(room_state(store)))
        if objects or actions:
            add("kernel", f"对象列表：{objects}\n动作列表：{actions}")
    else:
        if pol["allow_activity"]:
            adds = activity_digest(store, pol["max_activity"])
            if adds:
                add("activity_digest", "\n".join(adds))
        if decision:
            add("kernel", f"你的决定：{decision}")
        if understanding:
            add("kernel", f"你理解到的意思：{understanding}")
        if evidence:
            add("kernel", f"核对结论（只能照它说）：{evidence}")

    body = "\n\n".join(b["text"] for b in blocks if b["class"] != "current_user")
    prompt = (INSTRUCTIONS[kind] + "\n\n" + body +
              "\n\n用户刚才说：" + text[:400]).strip()

    manifest = {
        "kind": kind,
        "blocks": [{"class": b["class"], "chars": b["chars"]} for b in blocks],
        "chars": len(prompt),
        "sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "truncated": budget <= 0,
    }
    return {"prompt": prompt, "manifest": manifest, "blocks": blocks}
