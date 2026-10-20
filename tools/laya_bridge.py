#!/usr/bin/env python3
"""Laya 决策模型的独立桥：一个 JSON 进，一个 JSON 出。

只从**锁定本地目录**加载，全程离线：
- 进程一开始就设 HF_HUB_OFFLINE / TRANSFORMERS_OFFLINE，杜绝联网取权重；
- 加载前按清单核对每个文件的 size 与 sha256，不一致直接失败；
- 不做 subfolder="multilingual" 的仓库解析，也不回退到别的 revision。

由 `localstack.Laya` 用独立 venv 的 python 启动。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time

# 必须在 import laya 之前。
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_DATASETS_OFFLINE"] = "1"
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_files(files: list[dict]) -> dict:
    bad = []
    for f in files:
        p = f.get("path") or ""
        if not p or not os.path.exists(p):
            bad.append({"path": p, "why": "missing"})
            continue
        size = os.path.getsize(p)
        if f.get("size") and size != f["size"]:
            bad.append({"path": p, "why": f"size {size} != {f['size']}"})
            continue
        if f.get("sha256") and sha256(p) != f["sha256"]:
            bad.append({"path": p, "why": "sha256 mismatch"})
    return {"ok": not bad, "problems": bad}


def build_question(q: dict, name: str) -> dict:
    t = q.get("type")
    if t == "choice":
        crit = q.get("criteria")
        if not isinstance(crit, dict):
            crit = {o: o for o in (q.get("options") or [])}
        return {name: {"type": "choice",
                       "instructions": q.get("instructions")
                       or "Which option best fits the state?",
                       "criteria": crit}}
    if t == "score":
        return {name: {"type": "score",
                       "instructions": q.get("instructions") or "How much?",
                       "criteria": q.get("criteria") or ["low", "medium", "high"]}}
    return {name: {"type": "noul",
                   "instructions": q.get("instructions") or q.get("proposition")
                   or "Is this true?"}}


def run(payload: dict) -> dict:
    local_dir = payload.get("local_dir") or ""
    files = payload.get("files") or []
    chk = check_files(files)
    if not chk["ok"]:
        return {"ok": False, "error": "weights_failed_integrity",
                "problems": chk["problems"]}
    if not os.path.isdir(local_dir):
        return {"ok": False, "error": f"local_dir_missing: {local_dir}"}

    import laya
    ver = getattr(laya, "__version__", "unknown")

    state = payload.get("state") or ""
    q = payload.get("question") or {}
    name = q.get("name") or "decision"

    t0 = time.time()
    agent = laya.load(local_dir)          # 本地目录，不是仓库 id
    load_s = time.time() - t0

    t1 = time.time()
    res = laya.decide(agent, state, questions=build_question(q, name))
    ms = (time.time() - t1) * 1000

    out = {"ok": True, "laya": ver, "offline": os.environ.get("HF_HUB_OFFLINE") == "1",
           "local_dir": local_dir, "files_checked": len(files),
           "load_s": round(load_s, 2), "ms": round(ms, 1)}
    if isinstance(res, dict):
        out["answers"] = res
        v = res.get(name)
        if isinstance(v, dict):
            out["choice"] = v.get("choice")
            out["probabilities"] = v.get("probabilities")
    return out


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "--decide"
    raw = "" if mode in ("--probe", "--check") else sys.stdin.read()
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError as e:
        print(json.dumps({"ok": False, "error": f"bad json: {e}"}))
        return 2

    files = payload.get("files") or []
    if mode in ("--check",):
        print(json.dumps(check_files(files), ensure_ascii=False))
        return 0
    if mode == "--probe":
        chk = check_files(files)
        try:
            import laya
            ver = getattr(laya, "__version__", "unknown")
        except Exception as e:                        # noqa: BLE001
            print(json.dumps({"ok": False, "reason": f"{type(e).__name__}: {e}"},
                             ensure_ascii=False))
            return 1
        print(json.dumps({"ok": chk["ok"], "laya": ver, "offline": True,
                          "problems": chk["problems"], "files_checked": len(files)},
                         ensure_ascii=False))
        return 0 if chk["ok"] else 3
    try:
        print(json.dumps(run(payload), ensure_ascii=False))
        return 0
    except Exception as e:                            # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"},
                         ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
