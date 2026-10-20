#!/usr/bin/env python3
"""生成/更新本地认知组件的锁定清单（含 sha256）。

只在权重与运行时都到位后运行；不会下载、不会改权重。
用法：python tools/lock_local_models.py [--models-dir ...] [--write]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "config", "local-models.lock.json")
DEFAULT_MODELS = os.path.expanduser("~/.local/share/karen/models")
DEFAULT_LLAMA = os.path.expanduser("~/.local/share/karen/llama")
LAYA_PY = os.path.expanduser("~/.local/share/karen/pyenv-laya/bin/python")
LAYA_DIR = os.path.expanduser("~/.local/share/karen/models/laya-multilingual")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models-dir", default=DEFAULT_MODELS)
    ap.add_argument("--llama-dir", default=DEFAULT_LLAMA)
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()

    files = []
    for name in sorted(os.listdir(a.models_dir)):
        if name.endswith(".gguf"):
            p = os.path.join(a.models_dir, name)
            files.append({"path": p, "size": os.path.getsize(p), "sha256": sha256(p)})
    if not files:
        print("没有找到 gguf 权重")
        return 2

    binp = os.path.join(a.llama_dir, "llama-server")
    try:
        pr = subprocess.run([binp, "--version"], capture_output=True, text=True,
                            timeout=30, env={**os.environ,
                                             "LD_LIBRARY_PATH": a.llama_dir})
        ver = (pr.stdout or "") + (pr.stderr or "")
    except Exception as e:                        # noqa: BLE001
        print(f"运行时不可用：{e}")
        return 2
    version = next((ln.split("version:")[1].strip() for ln in ver.splitlines()
                    if "version:" in ln), "unknown")

    laya_files = []
    for root, dirs, fs in os.walk(LAYA_DIR):
        for name in sorted(fs):
            p = os.path.join(root, name)
            laya_files.append({"path": p, "rel": os.path.relpath(p, LAYA_DIR),
                               "size": os.path.getsize(p), "sha256": sha256(p)})

    manifest = {
        "schema": 1,
        "generation": {
            "name": "Qwen2.5-7B-Instruct-GGUF",
            "quant": "Q4_K_M",
            "license": "apache-2.0",
            "source": "https://huggingface.co/Qwen/Qwen2.5-7B-Instruct-GGUF",
            "ctx": 4096, "ngl": 99, "threads": 8,
            "files": files,
        },
        "decision": {
            "model": "convaiinnovations/laya",
            "subfolder": "multilingual",
            "license": "apache-2.0",
            "params": "322M",
            "python": LAYA_PY,
            "local_dir": LAYA_DIR,
            "revision": "7b928d828b7b0e022f929d9bd2e44165aa270148",
            "files": laya_files,
        },
        "runtime": {"binary": binp, "lib_dir": a.llama_dir, "version": version},
        "templates": {
            "version": "qwen-chat-1",
            "chat": "<|im_start|>system\n{system}<|im_end|>\n<|im_start|>user\n{user}<|im_end|>\n"
                    "<|im_start|>assistant\n",
            "stop": ["<|im_end|>", "<|im_start|>"],
        },
        "interface": "local-1",
        "rules": "0.1001",
    }
    text = json.dumps(manifest, ensure_ascii=False, indent=1)
    if a.write:
        open(OUT, "w", encoding="utf-8").write(text + "\n")
        print(f"写入 {OUT}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
