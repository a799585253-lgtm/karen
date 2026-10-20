"""外发载荷政策：什么可以离开这台机器，以及最多带多少。

这是所有外发的唯一入口——包括连续模式里派给 worker / reviewer 的请求。
每一段内容先标类别，再按**优先级**分配字符预算：

1. ``kernel``（决定、执行结果、核对依据）——必需，永不裁剪；放不下就明确失败
2. ``current_user``——必需，只做长度上限
3. ``activity_digest`` / ``room_state``——可选
4. ``recent_turns``——最后填，装不下就从最旧的丢

所以「最近对话很长」不会挤掉「她做出了什么决定、核对结论是什么」。

文件正文不在默认政策里：``allow_file_text=False``，工作派单遇到文件目标会明确阻塞并
请求额外授权，而不是偷偷把文件内容发出去。
"""
from __future__ import annotations

import hashlib
import json

DEFAULT_POLICY = {
    "max_messages": 8,       # 最近对话条数上限
    "max_activity": 4,       # 最近动作条数上限
    "max_chars": 2600,       # 数据块总字符上限（不含固定指令）
    "max_user_chars": 400,   # 当前这一句的硬上限
    "allow_turns": True,
    "allow_activity": True,
    "allow_room": True,
    "allow_file_text": False,  # 文件正文默认禁发，需单独授权
    "max_file_chars": 1200,    # 授权后单次最多带多少文件正文
}

ROOM_FIELDS = ("moisture", "read", "pages", "solved", "arranged")

MAX_INPUT_CHARS = 400  # 内核与网页输入的共同上限；超限明确拒绝，不静默截断


class InputTooLong(ValueError):
    """用户输入超过内核支持范围；调用方必须明确拒绝，不能发截断前半。"""

    def __init__(self, length: int, limit: int = MAX_INPUT_CHARS):
        self.length, self.limit = length, limit
        super().__init__(f"输入 {length} 字，超过上限 {limit} 字；请拆分或改用工作区文件")


class PayloadTooLarge(Exception):
    """必需内容放不进预算。宁可这轮不发送，也不发一份缺了决定的请求。"""

    def __init__(self, need: int, budget: int, parts: list[str]):
        self.need, self.budget, self.parts = need, budget, parts
        super().__init__(f"必需内容 {need} 字 > 预算 {budget} 字：{', '.join(parts)}")


def _private(payload: dict) -> bool:
    """保守判定：任何显式标记都当作私人，宁可不发。"""
    if not isinstance(payload, dict):
        return False
    if payload.get("private") is True or payload.get("shared") is False:
        return True
    if str(payload.get("visibility") or "").lower() in ("private", "personal"):
        return True
    if str(payload.get("space") or "").lower() in ("private", "personal", "个人"):
        return True
    return False


def _refs_private_conn(con, meta) -> bool:
    """meta 引用的来源事件若是私人，公开外壳也不能把它带回公开投影。"""
    if not isinstance(meta, dict):
        return False
    ids = []
    for k in ("source_event", "source_event_id", "quoted_event", "quoted_event_id",
              "quote_event", "quote_event_id"):
        v = meta.get(k)
        if isinstance(v, int):
            ids.append(v)
    for k in ("referenced_event_ids", "references", "refs"):
        v = meta.get(k)
        if isinstance(v, list):
            ids.extend(x for x in v if isinstance(x, int))
    for eid in ids[:20]:
        row = con.execute("SELECT payload FROM events WHERE id=?", (eid,)).fetchone()
        if not row:
            continue
        try:
            p = json.loads(row["payload"])
        except Exception:                            # noqa: BLE001
            continue
        if isinstance(p, dict) and _private(p):
            return True
    return False


def _refs_private(store, meta) -> bool:
    return _refs_private_conn(store.conn, meta)


def event_private(con, payload: dict) -> bool:
    """公开投影统一判定：事件本身或它引用的来源是私人，就不公开。"""
    if not isinstance(payload, dict):
        return False
    if _private(payload):
        return True
    meta = payload.get("meta")
    if isinstance(meta, dict) and _private(meta):
        return True
    return _refs_private_conn(con, meta)


def recent_turns(store, limit: int = 8) -> list[dict]:
    """最近的对话，只要文本；私人条目和私密引用都不返回。"""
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
        if not isinstance(p, dict):
            continue
        text = p.get("text")
        if not isinstance(text, str):
            continue
        text = text.strip()
        if not text or event_private(store.conn, p):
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
        "target：房间对象从给定对象列表里选；工作目标可以是 workspace 里的相对路径"
        "（例如 notes/brief.md）。两类都不确定就留空。action 只能从动作列表里选。\n"
        "指代词（它、那个、这）结合最近对话理解；仍不确定就留空。\n"
        "只输出 JSON：{\"intent\":\"...\",\"target\":\"...\",\"action\":\"...\","
        "\"content\":\"...\",\"claim\":\"...\",\"temporary\":false,"
        "\"understanding\":\"一句话复述\"}"),
    "reply": (
        "你在回答用户。决定已经由你和内核作出，不能更改，只能把它说清楚。\n"
        "只使用下面给出的真实经历与核对结论；没写到的后果一律不许补充，"
        "没做过的事不许说做过。不确定就说不确定。\n"
        "用中文回答，不超过 120 字，不要使用「作为一个 AI」这类说法。"),
}


def build(store, text: str, *, kind: str = "understand", policy: dict | None = None,
          objects: str = "", actions: str = "", decision: str = "",
          evidence: str = "", understanding: str = "") -> dict:
    """按优先级组装一段可外发文本。不发送、不写库。

    必需块放不下时抛 PayloadTooLarge——调用方必须放弃这次调用，而不是发半份。
    """
    pol = {**DEFAULT_POLICY, **(policy or {})}
    budget = pol["max_chars"]
    user_cut = (text or "").strip()[:pol["max_user_chars"]]
    if not user_cut:
        raise PayloadTooLarge(0, budget, ["current_user 为空"])

    # ---- 1. 必需：内核依据（决定 / 执行结果 / 核对结论）
    kernel_parts = []
    if decision:
        kernel_parts.append(f"你的决定：{decision}")
    if understanding:
        kernel_parts.append(f"你理解到的意思：{understanding}")
    if evidence:
        kernel_parts.append(f"核对结论（只能照它说）：{evidence}")
    kernel_text = "\n".join(kernel_parts)

    required = len(user_cut) + len(kernel_text)
    if required > budget:
        raise PayloadTooLarge(required, budget,
                              [k for k, v in (("current_user", user_cut),
                                              ("kernel", kernel_text)) if v])
    budget -= required

    # 图标顺序：当前句 → 内核 → 活动/房间 → 历史
    blocks: list[dict] = [{"class": "current_user", "chars": len(user_cut), "text": user_cut}]
    if kernel_text:
        blocks.append({"class": "kernel", "chars": len(kernel_text), "text": kernel_text})

    dropped_turns = 0
    truncated = False

    def add_optional(cls: str, lines: list[str]) -> None:
        nonlocal budget, truncated
        body = "\n".join(lines).strip()
        if not body or budget <= 0:
            return
        if len(body) > budget:
            body = body[:max(0, budget - 1)] + "…"
            truncated = True
        budget -= len(body)
        blocks.append({"class": cls, "chars": len(body), "text": body})

    if kind == "understand":
        if pol["allow_room"]:
            add_optional("room_state", room_state(store))
        if objects or actions:
            add_optional("kernel", [f"对象列表：{objects}", f"动作列表：{actions}"])
    else:
        if pol["allow_activity"]:
            add_optional("activity_digest", activity_digest(store, pol["max_activity"]))

    if pol["allow_turns"]:
        turns = recent_turns(store, pol["max_messages"])
        kept: list[str] = []
        for t in reversed(turns):                    # 从最新往回装
            line = f"{'用户' if t['role'] == 'user' else '凯伦'}：{t['text']}"
            if len(line) > budget:
                if budget > 40 and not kept:
                    kept.append(line[:budget - 1] + "…")
                    truncated = True
                    budget = 0
                break
            kept.append(line)
            budget -= len(line) + 1
        kept.reverse()
        dropped_turns = len(turns) - len(kept)
        if kept:
            body = "\n".join(kept)
            blocks.append({"class": "recent_turns", "chars": len(body), "text": body})

    body = "\n\n".join(b["text"] for b in blocks if b["class"] != "current_user")
    prompt = (INSTRUCTIONS[kind] + "\n\n" + body +
              "\n\n用户刚才说：" + user_cut).strip()

    manifest = {
        "kind": kind,
        "blocks": [{"class": b["class"], "chars": b["chars"]} for b in blocks],
        "chars": len(prompt),
        "data_chars": sum(b["chars"] for b in blocks),
        "sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "truncated": truncated,
        "dropped_turns": dropped_turns,
        "required_chars": required,
        "budget": pol["max_chars"],
    }
    return {"prompt": prompt, "manifest": manifest, "blocks": blocks}
