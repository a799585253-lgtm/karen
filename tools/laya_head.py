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


def load_rows(path: str = SC) -> list[dict]:
    rows = []
    for line in open(path, encoding="utf-8"):
        s = json.loads(line)
        exp = ((s.get("decision") or {}).get("verdict")
               or (s.get("expected") or {}).get("verdict"))
        if exp in LABELS:
            s["_label"] = exp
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


def group_of(r: dict) -> str:
    import hashlib
    return "req-" + hashlib.sha1((r.get("input") or r.get("id", "")).encode()).hexdigest()[:8]


def loo_grouped(X, y, groups):
    """留一组：同情景的不同状态要么都在训练，要么都在测试。"""
    hit = tot = 0
    for g in sorted(set(groups)):
        test = np.array([x == g for x in groups])
        if test.all() or (~test).sum() < len(LABELS):
            continue
        W, b = fit_head(X[~test], y[~test])
        pred = predict(W, b, X[test])
        hit += int((pred == y[test]).sum())
        tot += int(test.sum())
    return (hit / tot) if tot else 0.0, tot


def predict_text(text: str) -> int:
    """用候选头做一次真实推理：加载 → 归一化 → argmax。候选不存在就报错。"""
    if not os.path.exists(OUT):
        print(json.dumps({"ok": False, "error": "候选不存在，先跑 --fit"}, ensure_ascii=False))
        return 2
    cand = json.load(open(OUT, encoding="utf-8"))
    m = localstack.load_manifest()
    os.environ["HF_HUB_OFFLINE"] = "1"
    import laya                                       # noqa: E402
    agent = laya.load(m["decision"]["local_dir"])
    X = embed(agent, [text])
    X = (X - np.array(cand["mean"])) / np.array(cand["std"])
    W, b = np.array(cand["W"]), np.array(cand["b"])
    logits = (X @ W + b)[0]
    p = np.exp(logits - logits.max())
    p = p / p.sum()
    print(json.dumps({"ok": True, "verdict": LABELS[int(p.argmax())],
                      "probs": {k: round(float(v), 3) for k, v in zip(LABELS, p)},
                      "source": "training/out/laya-head.json",
                      "kind": cand["kind"]}, ensure_ascii=False))
    return 0


def main() -> int:
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--fit", action="store_true")
    ap.add_argument("--predict", default="")
    ap.add_argument("--config", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    rows_path = SC
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from train_config import (HEAD_EVAL, HEAD_TRAIN, effective_head,
                              inspect_head, load, norm_out)
    if a.dry_run:
        if a.config:
            eff = effective_head(load(a.config, "head"))
        else:
            eff = {"base": "convaiinnovations/laya", "subfolder": "multilingual",
                   "data": HEAD_TRAIN, "eval": HEAD_EVAL,
                   "out": norm_out("training/out/laya-head.json", "output.file")}
        stats = inspect_head(eff["data"], eff["eval"])
        print("生效参数：" + json.dumps(eff, ensure_ascii=False))
        print("数据：" + json.dumps(stats, ensure_ascii=False))
        return 0
    if a.config:
        eff = effective_head(load(a.config, "head"))
        print("生效参数：" + json.dumps(eff, ensure_ascii=False))
        rows_path = eff["data"]
        OUT = eff["out"]
    if a.predict:
        return predict_text(a.predict)
    if not a.fit:
        print("需要 --fit、--predict 或 --dry-run")
        return 2

    m = localstack.load_manifest()
    laya_m = localstack.Laya(m)
    ok, why = laya_m.available()
    if not ok:
        print(json.dumps({"ok": False, "error": why}, ensure_ascii=False))
        return 2

    rows = load_rows(rows_path)
    if len(rows) < 3:
        print(json.dumps({"ok": False, "error": f"样本太少（{len(rows)}）"}, ensure_ascii=False))
        return 2

    # 复用 bridge 的离线加载：直接调 laya
    os.environ["HF_HUB_OFFLINE"] = "1"
    sys.path.insert(0, os.path.join(m["decision"]["python"], "..", "lib"))
    import laya                                       # noqa: E402
    agent = laya.load(m["decision"]["local_dir"])
    texts = []
    for r in rows:
        st = r.get("state") or {}
        state_txt = st.get("text") or json.dumps(st, ensure_ascii=False)
        texts.append(f"状态：{state_txt}\n请求：{r.get('input', '')}")
    X = embed(agent, texts)
    mu, sd = X.mean(axis=0), X.std(axis=0) + 1e-6
    X = (X - mu) / sd
    y = np.array([LABELS.index(r["_label"]) for r in rows])
    groups = [group_of(r) for r in rows]
    W, b = fit_head(X, y)
    acc, n_eval = loo_grouped(X, y, groups)
    res = {"ok": True, "kind": "linear-head-on-frozen-laya", "n": len(rows),
           "n_groups": len(set(groups)), "dim": int(X.shape[1]),
           "loo_group_accuracy": round(float(acc), 3), "n_eval": n_eval,
           "labels": LABELS, "auto_promote": False,
           "note": ("冻结编码器 + 线性头；留一组交叉验证。"
                    "这不是 Laya 官方 RL 微调，也不改共享权重；"
                    "样本少，只证明管线可跑，不构成能力或泛化保证。")}
    print(json.dumps({k: v for k, v in res.items() if k != "note"}, ensure_ascii=False, indent=1))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump({**res, "mean": mu.tolist(), "std": sd.tolist(),
               "W": W.tolist(), "b": b.tolist()},
              open(OUT, "w", encoding="utf-8"), ensure_ascii=False)
    print("候选写入", OUT, "（不会自动替换运行中的权重）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
