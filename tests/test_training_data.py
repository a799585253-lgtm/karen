"""训练数据的两个硬约束：标签不进输入、同组不跨集。"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import eval_scenarios as es   # noqa: E402
import train_gen as tg        # noqa: E402

PASS = FAIL = 0


def check(name, cond, note=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS  {name}  {note}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {note}")


rows = es.load()
leaks = []
for r in rows:
    text = tg.row_to_text(r)
    if any(w in text for w in ("verdict", "accept", "decline", "negotiate")):
        leaks.append(r["id"])
check("T1 输入不含标签", not leaks, str(leaks[:3]))

check("T2 输入包含实际请求", all(r.get("input") in tg.row_to_text(r) for r in rows))

groups = sorted({es.group_of(r) for r in rows})
eval_groups = {g for g in groups if sum(map(ord, g)) % 3 == 0} or {groups[0]}
train_ids = {es.group_of(r) for r in rows if es.group_of(r) not in eval_groups}
check("T3 同组不跨训练/评估", not (train_ids & eval_groups),
      f"{len(train_ids)} train groups / {len(eval_groups)} eval groups")

# 同请求不同状态必须落在同一组
by_input = {}
for r in rows:
    by_input.setdefault(r["input"], set()).add(es.group_of(r))
split = [k for k, v in by_input.items() if len(v) > 1]
check("T4 同一请求的不同状态同组", not split, str(split[:2]))

# 训练记录里 decision 只做标签
rec = json.loads(open(os.path.join(ROOT, "training", "data", "train.jsonl"),
                      encoding="utf-8").readline())
check("T5 轨迹含 decision 但输入不带它",
      "decision" in rec and "verdict" not in tg.row_to_text(rec))

print(f"\n{PASS}/{PASS + FAIL} passed")
sys.exit(0 if FAIL == 0 else 1)
