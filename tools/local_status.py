#!/usr/bin/env python3
"""只读输出本地认知组件的真实状态：清单、权重、运行时、Laya。"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import localstack   # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=None)
    ap.add_argument("--hash", action="store_true", help="校验权重 sha256（慢）")
    a = ap.parse_args()
    try:
        m = localstack.load_manifest(a.manifest)
    except localstack.LocalUnavailable as e:
        print(f"清单不可用：{e}")
        return 2
    v = localstack.verify(m, check_hash=a.hash)
    s = localstack.status(m)
    print(json.dumps({"status": s, "verify_now": v}, ensure_ascii=False, indent=1))
    return 0 if v["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
