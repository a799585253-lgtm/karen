#!/usr/bin/env python3
"""Laya 决策头：冻结编码器 + 线性头（可运行的最小管线）。

不是官方 RL 微调，也不改 Laya 权重：
- 用 `laya.embed_fn_from_agent` 取情景的状态/请求嵌入（只读）；
- 在其上训练一个 numpy 线性分类头（accept/negotiate/decline），L2 + softmax；
- 留一交叉验证报告准确率；
- 候选写到 training/out/laya-head.json，`auto_promote: false`。

  python tools/laya_head.py --fit
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
from karen import localstack                      # noqa: E402

SC = os.path.join(ROOT, "training", "scenarios.jsonl")
OUT = os.path.join(ROOT, "training", "out", "laya-head.json")
LABELS = ["accept", "negotiate", "decline"]


def load_rows() -> list[dict]:
    rows = []
    for line in open(SC, encoding="utf-8"):
        s = json.loads(line)
        exp = (s.get("expected") or {}).get("verdict")
        if exp in LABELS:
            rows.append(s)
    return rows


def embed(agent, texts: list[str]) -> np.ndarray:
    import laya
    fn = laya.embed_fn_from_agent(agent)
    try:
        out = fn(texts)
    except TypeError:
        out = [fn(t) for t in texts]
    arr = np.asarray(out, dtype=np.float32)
    return arr.reshape(len(texts), -1)


def fit_head(X: np.ndarray, y: np.ndarray, *, epochs: int = 400, lr: float = 0.1,
             l2: float = 1e-3) -> tuple[np.ndarray, float]:
    n, d = X.shape
    W = np.zeros((d, len(LABELS)), dtype=np.float32)
    b = np.zeros(len(LABELS), dtype=np.float32)
    Y = np.eye(len(LABELS), dtype=np.float32)[y]
    for _ in range(epochs):
        logits = X @ W + b
        logits -= logits.max(axis=1, keepdims=True)
        p = np.exp(logits)
        p /= p.sum(axis=1, keepdims=True)
        g = (p - Y) / n
        W -= lr * (X.T @ g + l2 * W)
        b -= lr * g.sum(axis=0)
    return W, b


def predict(W, b, X):
    logits = X @ W + b
    return logits.argmax(axis=1)


def loo(X, y):
    hit = 0
    for i in range(len(y)):
        mask = np.arange(len(y)) != i
        W, b = fit_head(X[mask], y[mask])
        hit += int(predict(W, b, X[i:i + 1])[0] == y[i])
    return hit / len(y)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fit", action="store_true")
    a = ap.parse_args()
    if not a.fit:
        print("需要 --fit")
        return 2

    m = localstack.load_manifest()
    laya_m = localstack.Laya(m)
    ok, why = laya_m.available()
    if not ok:
        print(json.dumps({"ok": False, "error": why}, ensure_ascii=False))
        return 2

    rows = load_rows()
    if len(rows) < 3:
        print(json.dumps({"ok": False, "error": f"样本太少（{len(rows)}）"}, ensure_ascii=False))
        return 2

    # 复用 bridge 的离线加载：直接调 laya
    os.environ["HF_HUB_OFFLINE"] = "1"
    sys.path.insert(0, os.path.join(m["decision"]["python"], "..", "lib"))
    import laya                                       # noqa: E402
    agent = laya.load(m["decision"]["local_dir"])
    texts = [r.get("state", {}).get("text") or json.dumps(r.get("state", {}), ensure_ascii=False)
             + " " + r.get("input", "") for r in rows]
    X = embed(agent, texts)
    X = (X - X.mean(axis=0)) / (X.std(axis=0) + 1e-6)
    y = np.array([LABELS.index(r["expected"]["verdict"]) for r in rows])
    W, b = fit_head(X, y)
    acc = loo(X, y)
    res = {"ok": True, "kind": "linear-head-on-frozen-laya", "n": len(rows),
           "dim": int(X.shape[1]), "loo_accuracy": round(float(acc), 3),
           "labels": LABELS, "auto_promote": False,
           "note": "冻结编码器 + 线性头，非官方 RL 微调；样本少，只证明管线可跑。"}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump({**res, "W": W.tolist(), "b": b.tolist()}, open(OUT, "w", encoding="utf-8"),
              ensure_ascii=False)
    print("候选写入", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
