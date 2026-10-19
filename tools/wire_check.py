#!/usr/bin/env python3
"""一次性接线验证：只发一句固定合成提示，不碰实例内容。

用法：
  bin/karen-live 不支持这个子命令，直接：
  KAREN_MODEL_API_KEY=... python3 tools/wire_check.py --state /tmp/karen-wire

发送内容固定为下面 PROMPT 这一句，不附加实例状态、历史、文件或日志。
账本走全机账本（与界面同一个），因此这次调用计入现有额度。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import metering, spend as ledger      # noqa: E402
from karen.runtime import Runtime                # noqa: E402

PROMPT = "这是一次合成接线测试。请只回复：你好，我是凯伦。"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--model-config", default=os.path.join(HERE, "..", "config", "model.local.json"))
    a = ap.parse_args()

    key = os.environ.get("KAREN_MODEL_API_KEY")
    if not key:
        print("KAREN_MODEL_API_KEY 未设置，未发送任何请求")
        return 2
    cfg = metering.load_config(a.model_config)

    conn = ledger.connect()
    before = ledger.summary(conn)
    conn.close()
    print(f"发送前：{before['grant']} {before['attempts']}/{before['cap']} 次，"
          f"可用 {before['avail_fen']} 分")
    print(f"目标：{cfg['base_url']}  模型：{cfg['model']}")
    print(f"外发文本（{len(PROMPT)} 字）：{PROMPT}")

    rt = Runtime(a.state, offline=False,
                 network_allow={("127.0.0.1", 7863)})
    try:
        r = metering.call(rt.store, rt.clock, cfg, PROMPT, key)
        print(f"\n结果：status={r['status']} in={r['in_tokens']} out={r['out_tokens']} "
              f"cost_fen={r['cost_fen']} error={r['error']}")
        print(f"回复：{r['text']}")
        conn = ledger.connect()
        after = ledger.summary(conn)
        conn.close()
        print(f"\n发送后：{after['attempts']}/{after['cap']} 次，"
              f"可用 {after['avail_fen']} 分，占用 {after['held_fen']} 分")
        ok = r["status"] == "ok" and bool(r["text"])
        print("接线：成功" if ok else "接线：失败")
        json.dump({"status": r["status"], "reply": r["text"],
                   "in_tokens": r["in_tokens"], "out_tokens": r["out_tokens"],
                   "cost_fen": r["cost_fen"], "error": r["error"],
                   "before": before, "after": after},
                  open(os.path.join(a.state, "wire_check.json"), "w"),
                  ensure_ascii=False, indent=1)
        return 0 if ok else 1
    finally:
        rt.close()


if __name__ == "__main__":
    sys.exit(main())
