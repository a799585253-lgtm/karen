#!/usr/bin/env python3
"""Laya 校准训练（有界、离线）。

这一版做的是**温度校准**，不是重新训练编码器：
- 用情景集跑真实 Laya，收集每个选项的概率；
- 在 [0.5, 3.0] 网格上拟合一个温度，使 NLL 最小；
- 写出候选 `training/out/laya-calibration.json`，`auto_promote: false`。

它不改运行中的权重，也不下载别的模型。完整微调（决策头）需要 GPU 与上游脚本，
本文件会明确拒绝假装做了。

  python tools/laya_train.py --fit
  python tools/laya_train.py --fit --dry-run     # 只看数据与基线，不写候选
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
from karen import localstack   # noqa: E402

SC = os.path.join(ROOT, "training", "scenarios.jsonl")
OUT = os.path.join(ROOT, "training", "out", "laya-calibration.json")
OPTIONS = ["accept", "negotiate", "decline"]


def collect() -> list[dict]:
    m = localstack.load_manifest()
    laya = localstack.Laya(m)
    ok, why = laya.available()
    if not ok:
        raise SystemExit(f"Laya 不可用：{why}")
    rows = []
    for line in open(SC, encoding="utf-8"):
        s = json.loads(line)
        exp = (s.get("expected") or {}).get("verdict")
        if not exp:
            continue
        r = laya.decide(json.dumps(s.get("state", {}), ensure_ascii=False),
                        {"type": "choice", "options": OPTIONS,
                         "instructions": "Given her state, accept, negotiate or decline?"})
        ans = (r.get("answers") or {}).get("decision") or {}
        probs = ans.get("probabilities") or {}
        if not probs:
            continue
        rows.append({"id": s["id"], "expected": exp, "probs": probs})
    return rows


def nll(rows: list[dict], T: float) -> float:
    out = 0.0
    for r in rows:
        z = [r["probs"].get(o, 0.0) ** (1 / T) for o in OPTIONS]
        s = sum(z) or 1e-9
        p = (r["probs"].get(r["expected"], 0.0) ** (1 / T)) / s
        out -= math.log(max(p, 1e-9))
    return out / max(len(rows), 1)


def fit(rows: list[dict]) -> dict:
    best = min(((round(0.5 + 0.1 * i, 1), nll(rows, 0.5 + 0.1 * i)) for i in range(26)),
               key=lambda x: x[1])
    return {"temperature": best[0], "nll": round(best[1], 4),
            "baseline_nll": round(nll(rows, 1.0), 4), "n": len(rows)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fit", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not a.fit:
        print("需要 --fit（这是校准，不是完整微调）")
        return 2
    rows = collect()
    if not rows:
        print("没有可用样本")
        return 2
    res = fit(rows)
    res["auto_promote"] = False
    res["kind"] = "temperature-calibration"
    res["note"] = ("只校准输出温度的缩放，不重训编码器/决策头；"
                   "完整微调需 GPU 与上游脚本，本工具不假装完成。")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if not a.dry_run:
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        json.dump(res, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("候选已写入", OUT, "（不会自动替换运行中的权重）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
