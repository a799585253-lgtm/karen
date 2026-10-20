#!/usr/bin/env python3
"""把实例事件导出成统一轨迹（默认脱敏）。

规则：
- 私人事件（payload.private / visibility=private）整条跳过。
- 文件正文不进轨迹，只记 tool 与路径。
- 输出一行一个 JSON，字段见 training/README.md。

用法：
  python tools/to_trajectory.py --state <实例> --out training/data/train.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen.store import Store            # noqa: E402
from karen.core import Clock             # noqa: E402


def private(p: dict) -> bool:
    return bool(p.get("private") is True
                or str(p.get("visibility") or "").lower() == "private")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--include-synthetic", action="store_true")
    a = ap.parse_args()

    db = os.path.join(a.state, "karen.db")
    if not os.path.exists(db):
        print(f"没有实例库：{db}")
        return 2
    store = Store(db, Clock())
    rows = list(store.conn.execute(
        "SELECT id, kind, payload FROM events ORDER BY id"))
    store.close()

    turns, out = [], []
    for r in rows:
        try:
            p = json.loads(r["payload"])
        except Exception:                    # noqa: BLE001
            continue
        if private(p):
            continue
        if r["kind"] in ("user_message", "assistant_message"):
            turns.append({"role": "user" if r["kind"] == "user_message" else "karen",
                          "text": (p.get("text") or "")[:400]})
            turns = turns[-8:]
            if r["kind"] == "assistant_message" and turns:
                rec = {
                    "id": f"evt-{r['id']}",
                    "source": f"instance/{os.path.basename(a.state)}",
                    "synthetic": bool(a.include_synthetic and p.get("synthetic")),
                    "state": {"turns": len(turns)},
                    "input": next((t["text"] for t in reversed(turns)
                                   if t["role"] == "user"), ""),
                    "context": [f"{t['role']}：{t['text']}" for t in turns[:-1]],
                    "decision": {"intent": p.get("intent"),
                                 "verdict": p.get("decision")},
                    "action": {"kind": "reply", "text": (p.get("text") or "")[:400]},
                    "outcome": {"ok": True, "code": "reply.sent"},
                    "receipts": [],
                }
                out.append(rec)

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        for rec in out:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    digest = hashlib.sha256(open(a.out, "rb").read()).hexdigest()
    print(f"写入 {len(out)} 条 → {a.out}  sha256={digest[:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
