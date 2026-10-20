#!/usr/bin/env python3
"""Laya 决策模型的独立桥：一个 JSON 进，一个 JSON 出。

由 `localstack.Laya` 用独立 venv 的 python 启动，避免把 torch 装进主环境。
`--probe` 只检查包是否可用，不加载权重、不下载。

输入：{"model": "...", "state": "...", "question": {"type": "choice|score|noul", ...}}
输出：{"ok": true, "choice": "...", "probs": {...}, "ms": 12.3}
或    {"ok": false, "error": "..."}
"""
from __future__ import annotations

import json
import sys
import time


def probe() -> int:
    try:
        import laya                                   # noqa: F401
        ver = getattr(laya, "__version__", "unknown")
        print(json.dumps({"ok": True, "version": ver}))
        return 0
    except Exception as e:                            # noqa: BLE001
        print(json.dumps({"ok": False, "reason": f"{type(e).__name__}: {e}"}))
        return 1


def run(payload: dict) -> dict:
    import laya
    model = payload.get("model") or "convaiinnovations/laya"
    state = payload.get("state") or ""
    q = payload.get("question") or {}

    t0 = time.time()
    # 上游把多语言 checkpoint 放在 multilingual/ 子目录。
    agent = laya.load(model, subfolder="multilingual")
    load_s = time.time() - t0

    t1 = time.time()
    # 上游的 questions 形状：{名称: {"type": "choice|score|noul", "instructions": ..., "criteria": ...}}
    name = q.get("name") or "decision"
    if q.get("type") == "choice":
        opts = q.get("options") or []
        question = {name: {"type": "choice",
                           "instructions": q.get("instructions")
                           or "Which option best fits the state?",
                           "criteria": {o: o for o in opts}}}
    elif q.get("type") == "score":
        crit = q.get("criteria") or ["low", "medium", "high"]
        question = {name: {"type": "score", "instructions":
                           q.get("instructions") or "How much?", "criteria": crit}}
    else:
        question = {name: {"type": "noul", "instructions":
                           q.get("proposition") or q.get("instructions")
                           or "Is this true?"}}
    res = laya.decide(agent, state, questions=question)
    ms = (time.time() - t1) * 1000

    out = {"ok": True, "load_s": round(load_s, 2), "ms": round(ms, 1),
           "raw_type": type(res).__name__}
    if isinstance(res, dict):
        out["answers"] = res
        v = res.get(name)
        out["choice"] = v.get("choice") if isinstance(v, dict) else v
    # 尽量把常见返回结构摊平，但不编造字段。
    if isinstance(res, dict):
        out.update({k: v for k, v in res.items() if k in
                    ("choice", "label", "probs", "probabilities", "score", "p", "value")})
        if "choice" not in out and "label" in out:
            out["choice"] = out["label"]
    elif isinstance(res, (list, tuple)) and res:
        first = res[0]
        if isinstance(first, dict):
            out.update({k: v for k, v in first.items() if k in
                        ("choice", "label", "probs", "probabilities", "score", "p", "value")})
            out.setdefault("choice", first.get("label"))
        else:
            out["choice"] = first
    else:
        out["choice"] = res
    return out


def main() -> int:
    if "--probe" in sys.argv:
        return probe()
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError as e:
        print(json.dumps({"ok": False, "error": f"bad json: {e}"}))
        return 2
    try:
        print(json.dumps(run(payload), ensure_ascii=False))
        return 0
    except Exception as e:                            # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"},
                         ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
