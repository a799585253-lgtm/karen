"""公开活动投影：真实项目状态、公开事件与回执的同一份事实。

活动查询、页面“最近动作/项目”都从这里取，避免对话与 UI 各写一套过滤。
这里只读，不执行项目、不改状态；未来计划字段只作为 next，不冒充已完成。
"""
from __future__ import annotations

import json
import re

from . import payload


def _project_fact(p: dict) -> dict | None:
    if not isinstance(p, dict) or payload._private(p or {}):
        return None
    pid = p.get("id")
    if not pid:
        return None
    status = p.get("status") or "unknown"
    title = p.get("title") or pid
    art = p.get("artifact")
    result = p.get("result") if isinstance(p.get("result"), dict) else {}
    receipts = result.get("receipts") or []
    failures = p.get("failures") or []
    last_err = ""
    if failures and isinstance(failures[-1], dict):
        last_err = (failures[-1].get("error") or "")[:120]
    if status == "done":
        text = f"已完成项目「{title}」" + (f"，工件 {art}" if art else "")
    elif status in ("blocked", "failed"):
        text = f"项目「{title}」未完成" + (f"：{last_err}" if last_err else "")
    elif status == "running":
        nxt = (p.get("next_steps") or [""])[0]
        text = f"正在做项目「{title}」" + (f"，下一步：{nxt}" if nxt else "")
    else:
        text = f"项目「{title}」状态：{status}"
    return {"kind": "project", "source_project": pid,
            "status": status, "title": title, "artifact": art,
            "next_steps": list(p.get("next_steps") or [])[:3],
            "error": last_err, "receipts": receipts[-6:],
            "origin": p.get("origin"), "version": p.get("version"),
            "at": p.get("created_at"), "text": text}


def recent(store, projects=None, *, limit: int = 8) -> list[dict]:
    """返回最近的真实公开事实；无记录就是空列表，不补活动。"""
    con = getattr(store, "conn", store)
    facts: list[dict] = []
    ps = projects.list() if hasattr(projects, "list") else (projects or [])
    for p in ps[:20]:
        f = _project_fact(p)
        if f:
            facts.append(f)

    try:
        rows = list(con.execute(
            "SELECT id, occurred_at, kind, producer, payload FROM events "
            "WHERE kind IN ('notice','observation','assistant_message','user_message') "
            "ORDER BY id DESC LIMIT ?", (limit * 8,)))
    except Exception:                                  # noqa: BLE001
        rows = []
    for r in rows:
        try:
            p = json.loads(r["payload"])
        except Exception:                              # noqa: BLE001
            continue
        if not isinstance(p, dict) or payload.event_private(con, p):
            continue
        text = p.get("text")
        if not isinstance(text, str) or not text.strip():
            text = p.get("summary")
        if not isinstance(text, str) or not text.strip():
            if r["kind"] == "observation":
                text = f"{p.get('action') or ''} {p.get('target') or ''}".strip()
        if not isinstance(text, str) or not text.strip():
            continue
        kind = p.get("kind") or r["kind"]
        if r["kind"] == "observation":
            kind = "observation"
        if r["kind"] in ("user_message", "assistant_message"):
            continue                    # 对话本身不是“做过的事”
        fact = {"kind": kind, "source_event": int(r["id"]),
                "at": r["occurred_at"], "text": text.strip(),
                "project": p.get("project"), "artifact": p.get("artifact") or p.get("target"),
                "receipt": p.get("attempt_id") or p.get("receipt"),
                "status": p.get("status")}
        facts.append(fact)

    # 真实世界动作（有 id 与结果回执）也属于做过的事。
    try:
        rows = list(con.execute(
            "SELECT id, action, object_id, outcome, at FROM world_actions "
            "ORDER BY id DESC LIMIT ?", (limit,)))
    except Exception:                                  # noqa: BLE001
        rows = []
    for r in rows:
        try:
            o = json.loads(r["outcome"] or "{}")
        except Exception:                              # noqa: BLE001
            o = {}
        text = (o.get("text") or "").strip() if isinstance(o, dict) else ""
        if text:
            facts.append({"kind": "action", "source_action": int(r["id"]),
                          "at": r["at"], "text": f"{r['action']} {r['object_id']}：{text[:100]}",
                          "action": r["action"], "object_id": r["object_id"]})

    # 同一事件/项目只留一次；项目状态优先于同项目通知，但两者都保留来源 id。
    seen = set()
    out = []
    for f in facts:
        key = ("event", f.get("source_event")) if f.get("source_event") \
            else ("project", f.get("source_project")) if f.get("source_project") \
            else ("action", f.get("source_action"))
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    out.sort(key=lambda x: (str(x.get("at") or ""), x.get("source_event") or 0),
             reverse=True)
    return out[:limit]


def _project_line(f: dict) -> str:
    status = f.get("status")
    title = f.get("title") or "未命名项目"
    if status == "done":
        line = f"完成了「{title}」"
        if f.get("artifact"):
            line += f"，工件是 {f['artifact']}"
        return line
    if status == "running":
        line = f"正在做「{title}」"
        nxt = (f.get("next_steps") or [""])[0]
        if nxt:
            line += f"，下一步是{nxt}"
        return line
    if status in ("blocked", "failed"):
        return f"「{title}」还没完成" + (f"：{f.get('error')}" if f.get("error") else "")
    return f"「{title}」状态是{status}"


def answer(text: str, facts: list[dict]) -> dict:
    """按公开事实生成朴素回答；不把计划、兴趣或旧演示当已完成。"""
    if not facts:
        return {"reply": "记录里没有可核对的实际活动，我不编。", "sources": []}
    projects = [f for f in facts if f.get("source_project")]
    q = text or ""
    matched = []
    if "工作资料" in q:
        matched = [f for f in projects
                   if "工作资料" in (f.get("title", "") + f.get("text", ""))]
    if not matched:
        # 项目名至少两个字的重叠；不靠单个“项目/资料”之类泛词硬匹配。
        for f in projects:
            name = f.get("title") or ""
            grams = {name[i:i + 2] for i in range(max(0, len(name) - 1))}
            if sum(1 for g in grams if g and g in q) >= 2:
                matched.append(f)
    if re.search(r"(是不是你|是你).{0,12}(做|整理|完成)|你(?:做|整理|完成)的", q):
        done = [f for f in (matched or projects) if f.get("status") == "done"]
        if done:
            f = done[0]
            return {"reply": "是的，我" + _project_line(f) + "。",
                    "sources": [f.get("source_project")]}
        return {"reply": "记录里没有对应完成项目；我不把计划说成做过。",
                "sources": []}
    if re.search(r"(最近|刚才).{0,8}(完成|做完)|完成什么", q):
        done = [f for f in projects if f.get("status") == "done"]
        if done:
            return {"reply": "最近" + "；".join(_project_line(f) for f in done[:2]) + "。",
                    "sources": [f.get("source_project") for f in done[:2]]}
    chosen = (matched or projects or facts)[:3]
    lines = []
    sources = []
    for f in chosen:
        if f.get("kind") == "project" and f.get("source_project"):
            lines.append(_project_line(f))
            sources.append(f.get("source_project"))
        else:
            lines.append(f.get("text") or "")
            if f.get("source_event"):
                sources.append(f"event:{f['source_event']}")
            elif f.get("source_action"):
                sources.append(f"action:{f['source_action']}")
    return {"reply": "我按真实公开记录说：" + "；".join(lines) + "。",
            "sources": sources}
