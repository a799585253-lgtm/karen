#!/usr/bin/env python3
"""离线预览：这句话如果发出去，模型会收到什么。不调用模型、不花钱。

用法：
  bin/karen preview "刚才在干什么？"
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen.continuous import Continuous   # noqa: E402
from karen.runtime import Runtime         # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("text", nargs="+")
    a = ap.parse_args()
    text = " ".join(a.text)

    rt = Runtime(a.state, offline=True)
    try:
        c = Continuous(rt, {}, "")          # 预览不需要凭据
        p = c.preview(text)
        print("== 外发清单 ==")
        for k in ("understand", "reply"):
            m = p[k]
            print(f"{k}: {m['chars']} 字  sha256={m['sha256'][:12]}  "
                  f"blocks={[(b['class'], b['chars']) for b in m['blocks']]}")
        print("\n== 会发送的内容 ==")
        print(p["sample"])
        json.dump(p, open(os.path.join(a.state, "preview.json"), "w"),
                  ensure_ascii=False, indent=1)
        return 0
    finally:
        rt.close()


if __name__ == "__main__":
    sys.exit(main())
