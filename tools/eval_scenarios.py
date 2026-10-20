#!/usr/bin/env python3
"""情景集：构建训练数据 + 用真实 Laya 跑一次评测。

  --build   把 training/scenarios.jsonl 展开成统一轨迹，写 training/data/*.jsonl
  默认      用 Laya 对每条情景做 choice，报告准确率（不训练、不改权重）
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from karen import localstack   # noqa: E402

SC = os.path.join(ROOT, "training", "scenarios.jsonl")
DATA = os.path.join(ROOT, "training", "data")


def load():
    return [json.loads(l) for l in open(SC, encoding="utf-8") if l.strip()]


def group_of(r: dict) -> str:
    """分组键 = 请求本身：同一请求的不同个人状态必须同组，切分时不能跨集。"""
    import hashlib
    return "req-" + hashlib.sha1((r.get("input") or r.get("id", "")).encode()).hexdigest()[:8]


def build() -> int:
    os.makedirs(DATA, exist_ok=True)
    rows = load()
    groups = sorted({group_of(r) for r in rows})
    eval_groups = {g for g in groups if sum(map(ord, g)) % 3 == 0}
    if not eval_groups and groups:
        eval_groups = {groups[0]}
    tr = open(os.path.join(DATA, "train.jsonl"), "w", encoding="utf-8")
    ev = open(os.path.join(DATA, "eval.jsonl"), "w", encoding="utf-8")
    n_tr = n_ev = 0
    for s in rows:
        rec = {
            "id": s["id"], "group": group_of(s),
            "source": "synthetic/scenarios", "synthetic": True,
            "state": s.get("state", {}),
            "input": s.get("input", ""),
            "context": [],
            "decision": {"intent": s.get("expected", {}).get("intent") or "chat",
                         "verdict": s.get("expected", {}).get("verdict")},
            "action": {"kind": s.get("expected", {}).get("action") or "reply"},
            "outcome": {"ok": True, "code": "synthetic"},
            "receipts": [],
        }
        if rec["decision"]["verdict"] not in ("accept", "negotiate", "decline"):
            continue                        # 无标签情景不进入定向训练/评估
        if group_of(s) in eval_groups:
            ev.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n_ev += 1
        else:
            tr.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n_tr += 1
    tr.close(); ev.close()
    print(json.dumps({"rows": len(rows), "train": n_tr, "eval": n_ev,
                      "groups": len(groups), "eval_groups": sorted(eval_groups)},
                     ensure_ascii=False))
    print(f"写入 {DATA}")
    return 0


def evaluate() -> int:
    m = localstack.load_manifest()
    laya = localstack.Laya(m)
    ok, why = laya.available()
    if not ok:
        print(json.dumps({"ok": False, "error": why}, ensure_ascii=False))
        return 2
    rows, hit, abstain = [], 0, 0
    for s in load():
        exp = (s.get("expected") or {}).get("verdict")
        if not exp:
            continue
        state = json.dumps(s.get("state", {}), ensure_ascii=False)
        try:
            r = laya.decide(state, {"type": "choice",
                                    "options": ["accept", "negotiate", "decline"],
                                    "instructions": "Given her current state, should she "
                                                    "accept, negotiate or decline this request?"})
        except Exception as e:                      # noqa: BLE001
            rows.append({"id": s["id"], "error": f"{type(e).__name__}: {e}"})
            continue
        got = r.get("choice")
        ans = (r.get("answers") or {}).get("decision") or {}
        p = ans.get("probabilities") or {}
        hit += int(got == exp)
        abstain += int(bool(ans.get("confidence") is not None and ans.get("confidence") < 0.05))
        rows.append({"id": s["id"], "expected": exp, "got": got,
                     "p": {k: round(v, 3) for k, v in p.items()} if p else None})
    n = len([r for r in rows if "got" in r])
    print(json.dumps({"ok": True, "n": n, "accuracy": round(hit / n, 3) if n else None,
                      "abstain_like": abstain, "rows": rows}, ensure_ascii=False, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    a = ap.parse_args()
    return build() if a.build else evaluate()


if __name__ == "__main__":
    sys.exit(main())
