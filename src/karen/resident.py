"""居民状态的一句实话：她现在的内部状态、在做什么、卡在哪。

这里不做"人格文案"：所有句子都从表里取，缺数据就说缺数据。
反馈记账按消息事件 id 去重，轮询/刷新不会重复计入。
"""
from __future__ import annotations

import json
import time

from . import selfstate

FEEDBACK_PREFIX = "feedback:"


def _recent_notice(store, kinds: tuple[str, ...], limit: int = 1) -> list[dict]:
    q = ("SELECT id, occurred_at, payload FROM events WHERE kind='notice'"
         " AND json_extract(payload,'$.kind') IN (%s) ORDER BY id DESC LIMIT ?"
         % ",".join("?" * len(kinds)))
    rows = store.conn.execute(q, (*kinds, limit)).fetchall()
    out = []
    for r in rows:
        try:
            p = json.loads(r["payload"])
        except Exception:                             # noqa: BLE001
            continue
        out.append({"id": r["id"], "at": r["occurred_at"],
                    "kind": p.get("kind"), "text": p.get("text") or "",
                    "basis": p.get("basis") or "", "project": p.get("project")})
    return out


def snapshot(store, projects=None, *, limit: int = 4) -> dict:
    aff = selfstate.latest_affect(store)
    ints = [dict(r) for r in selfstate.interests(store)]
    ps = projects.list() if projects else []
    running = [p for p in ps if p.get("status") == "running"]
    done = [p for p in ps if p.get("status") == "done"]
    failed = [p for p in ps if p.get("status") in ("blocked", "failed")]
    rel = store.conn.execute("SELECT * FROM relationship ORDER BY updated_at DESC LIMIT 1"
                             ).fetchone() if _has(store, "relationship") else None
    return {
        "affect": {k: round(float(aff.get(k, 0)), 3) for k in
                   ("valence", "arousal", "control", "uncertainty", "relation")},
        "interests": [{"object": i["object_id"], "state": i["state"],
                       "weight": round(float(i["weight"]), 2), "visits": i["visits"],
                       "note": i.get("note") or ""} for i in ints[:limit]],
        "running": [{"title": p["title"], "stage": p.get("stage"), "artifact": p.get("artifact"),
                     "next": (p.get("next_steps") or [])[:2], "id": p["id"],
                     "why": p.get("why", "")[:40]} for p in running[:limit]],
        "done": [{"title": p["title"], "artifact": p.get("artifact")} for p in done[-limit:]],
        "blocked": [{"title": p["title"],
                     "error": (p.get("failures") or [{}])[-1].get("error", "")[:60]}
                    for p in failed[-limit:]],
        "last_choose": (_recent_notice(store, ("choose",)) or [{}])[0],
        "relationship": (dict(rel) if rel else {"trust": 0.5, "shared": 0}),
    }


def snapshot_db(db_path: str, projects=None, *, limit: int = 4) -> dict:
    """给 HTTP 线程用：另开只读连接，避免跨线程复用 Runtime 的 sqlite 连接。"""
    import sqlite3

    class _S:
        pass

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    s = _S()
    s.conn = conn
    try:
        return snapshot(s, projects, limit=limit)
    finally:
        conn.close()


def _has(store, table: str) -> bool:
    return bool(store.conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def digest_text(snap: dict) -> str:
    """给模型看的状态摘要：具体、可核对，不写套话。"""
    a = snap["affect"]
    bits = [f"内部状态（机制值）：效价 {a['valence']:+.2f}，唤醒 {a['arousal']:.2f}，"
            f"可控 {a['control']:.2f}，不确定 {a['uncertainty']:.2f}，"
            f"关系 {a['relation']:.2f}"]
    if snap["interests"]:
        bits.append("维持/试行的兴趣：" + "；".join(
            f"{i['object']}（{i['state']}，{i['note'][:24]}）" for i in snap["interests"][:3]))
    if snap["running"]:
        bits.append("正在做：" + "；".join(
            f"{p['title']}（阶段 {p['stage']}）" for p in snap["running"][:2]))
    if snap["done"]:
        bits.append("最近完成：" + "；".join(d["title"] for d in snap["done"][-2:]))
    if snap["blocked"]:
        bits.append("受阻：" + "；".join(f"{b['title']}（{b['error']}）" for b in snap["blocked"][-2:]))
    lc = snap.get("last_choose") or {}
    if lc.get("basis"):
        bits.append(f"上一次选择依据：{lc['basis'][:80]}")
    return "\n".join(bits)


def note_feedback(store, kind: str, text: str, message_id: int) -> dict:
    """在现有状态上做有界更新，不重置其它维度。

    affect.relation 是短时语气，relationship.trust 是慢变量，两者分开记账。
    同一消息 id 只记一次。
    """
    key = FEEDBACK_PREFIX + str(message_id)
    prior = store.conn.execute(
        "SELECT id FROM events WHERE kind='notice' AND json_extract(payload,'$.tag')=?",
        (key,)).fetchone()
    if prior:
        return {"recorded": False, "reason": "already"}

    sign = 1 if kind == "praise" else -1
    now = time.time()
    before = selfstate.latest_affect(store)
    delta = {"valence": 0.08 * sign, "arousal": 0.03 * sign,
             "relation": 0.03 * sign,
             "uncertainty": 0.02 if sign < 0 else -0.01}
    if sign < 0:
        delta["control"] = -0.02
    after = {k: float(before.get(k, 0)) for k in
             ("valence", "arousal", "control", "uncertainty", "relation")}
    for k, d in delta.items():
        lo, hi = (0.0, 1.0) if k in ("relation", "control", "uncertainty") else (-1.0, 1.0)
        after[k] = max(lo, min(hi, after[k] + d))

    store.conn.execute(
        "INSERT INTO affect(at, valence, arousal, control, uncertainty, relation, basis)"
        " VALUES(?,?,?,?,?,?,?)",
        (now, after["valence"], after["arousal"], after["control"],
         after["uncertainty"], after["relation"],
         json.dumps({"source": kind, "message_id": message_id,
                     "before": {k: round(v, 3) for k, v in before.items()
                                if isinstance(v, (int, float))},
                     "delta": delta}, ensure_ascii=False)))

    trust_delta = 0.02 * sign
    if _has(store, "relationship"):
        row = store.conn.execute("SELECT trust FROM relationship WHERE person='user'").fetchone()
        trust = float(row["trust"]) if row else 0.5
        trust = max(0.0, min(1.0, trust + trust_delta))
        store.conn.execute(
            "INSERT INTO relationship(person, trust, shared, note, updated_at)"
            " VALUES('user',?,?,'',?) ON CONFLICT(person) DO UPDATE SET trust=?,"
            " shared=shared+1, updated_at=?", (trust, 1, now, trust, now))
    store.append("notice", "karen", "self_report",
                 {"kind": "feedback", "tag": key, "polarity": kind,
                  "text": f"收到{'夸奖' if sign > 0 else '批评'}：{text[:40]}",
                  "delta": delta, "relation_before": round(float(before.get("relation", 0.5)), 3)},
                 episode="talk")
    return {"recorded": True, "polarity": kind,
            "delta_valence": delta["valence"],
            "relation": round(after["relation"], 3),
            "trust_delta": trust_delta}
