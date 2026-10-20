"""持久调度：项目推进、到期事项。没有到期事项就不做事，不烧 token。

表 `schedule` 存在实例库里：关闭网页、重启进程后仍然在。
"""
from __future__ import annotations

import json
import time


class Scheduler:
    def __init__(self, rt):
        self.rt = rt
        rt.store.conn.execute(
            "CREATE TABLE IF NOT EXISTS schedule("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "kind TEXT NOT NULL, due_at REAL NOT NULL,"
            "payload TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'pending',"
            "created_at REAL NOT NULL, done_at REAL)")

    def add(self, kind: str, due_at: float, payload: dict | None = None) -> int:
        cur = self.rt.store.conn.execute(
            "INSERT INTO schedule(kind,due_at,payload,status,created_at)"
            " VALUES(?,?,?,'pending',?)",
            (kind, due_at, json.dumps(payload or {}, ensure_ascii=False), time.time()))
        return int(cur.lastrowid)

    def cancel(self, kind: str, match: dict | None = None) -> int:
        rows = [r for r in self.pending() if r["kind"] == kind]
        n = 0
        for r in rows:
            p = json.loads(r["payload"])
            if match and any(p.get(k) != v for k, v in match.items()):
                continue
            self.rt.store.conn.execute(
                "UPDATE schedule SET status='cancelled', done_at=? WHERE id=?",
                (time.time(), r["id"]))
            n += 1
        return n

    def pending(self) -> list[dict]:
        return [dict(r) for r in self.rt.store.conn.execute(
            "SELECT * FROM schedule WHERE status='pending' ORDER BY due_at")]

    def due(self, now: float | None = None) -> list[dict]:
        now = now or time.time()
        return [r for r in self.pending() if r["due_at"] <= now]

    def next_in(self) -> float | None:
        p = self.pending()
        if not p:
            return None
        return max(0.0, p[0]["due_at"] - time.time())

    def mark(self, sid: int, status: str = "done") -> None:
        self.rt.store.conn.execute(
            "UPDATE schedule SET status=?, done_at=? WHERE id=?",
            (status, time.time(), sid))

    def run_due(self, handlers: dict) -> list[dict]:
        """handlers: {"project.advance": fn(payload) -> dict}"""
        out = []
        for row in self.due():
            fn = handlers.get(row["kind"])
            if not fn:
                self.mark(row["id"], "skipped")
                out.append({"id": row["id"], "kind": row["kind"], "skipped": True})
                continue
            try:
                res = fn(json.loads(row["payload"]))
                self.mark(row["id"], "done")
                out.append({"id": row["id"], "kind": row["kind"], "ok": True,
                            "result": res})
            except Exception as e:                       # noqa: BLE001
                self.mark(row["id"], "failed")
                out.append({"id": row["id"], "kind": row["kind"], "ok": False,
                            "error": f"{type(e).__name__}: {e}"})
        return out
