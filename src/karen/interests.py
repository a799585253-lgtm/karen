"""兴趣：她自己维持的方向，会影响选题、投入与放弃。

不是"默认爱好清单"：条目必须带来源（seed / self / user）和一句为什么，
界面与报告都要显示这个来源；脚本不得把 seed 说成自主发现。
"""
from __future__ import annotations

import time


def adopt(store, object_id: str, *, state: str = "maintained", weight: float = 0.6,
          note: str = "", origin: str = "self") -> dict:
    now = time.time()
    row = store.conn.execute("SELECT id FROM interests WHERE object_id=?",
                             (object_id,)).fetchone()
    if row:
        store.conn.execute("UPDATE interests SET state=?, weight=?, last_touch=?,"
                           " note=? WHERE object_id=?",
                           (state, weight, now, f"[{origin}] {note}", object_id))
    else:
        store.conn.execute(
            "INSERT INTO interests(id, object_id, state, weight, since, last_touch,"
            " visits, note) VALUES(?,?,?,?,?,?,?,?)",
            (f"it-{object_id[:24]}", object_id, state, weight, now, now, 0,
             f"[{origin}] {note}"))
    store.append("notice", "karen", "self_report",
                 {"kind": "interest", "object": object_id, "state": state,
                  "origin": origin, "text": f"开始维持：{object_id}"}, episode="life")
    return {"object_id": object_id, "state": state, "origin": origin}


def visit(store, object_id: str) -> int:
    store.conn.execute("UPDATE interests SET visits=visits+1, last_touch=? "
                       "WHERE object_id=?", (time.time(), object_id))
    row = store.conn.execute("SELECT visits FROM interests WHERE object_id=?",
                             (object_id,)).fetchone()
    return int(row["visits"]) if row else 0


def active(store) -> list[dict]:
    return [dict(r) for r in store.conn.execute(
        "SELECT object_id, state, weight, visits, note FROM interests"
        " WHERE state IN ('trial','maintained') ORDER BY weight DESC")]
