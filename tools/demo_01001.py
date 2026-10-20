#!/usr/bin/env python3
"""0.1001 贯穿演示：本地 7B 提出项目 → 选择 → 做出工件 → 记录 → 重启后仍在。

真实调用本地模型（llama.cpp + Qwen2.5-7B Q4），不使用云端额度。
实例是隔离目录，不碰 ~/.local/share/karen/instance。
"""
from __future__ import annotations

import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import localstack, project, wiki as wikimod   # noqa: E402
from karen.runtime import Runtime                        # noqa: E402

STATE = "/tmp/KAREN_01001"


def main() -> int:
    shutil.rmtree(STATE, ignore_errors=True)
    os.makedirs(STATE, exist_ok=True)
    os.environ["KAREN_SPEND_DB"] = os.path.join(STATE, "spend.db")
    m = localstack.load_manifest()
    gen = localstack.LocalGen(m, port=8733)
    rt = Runtime(STATE, offline=False, network_allow={("127.0.0.1", 8733)})
    w = wikimod.Wiki(os.path.join(STATE, "wiki"))
    ps = project.Projects(rt, w)
    try:
        print("== 启动本地模型 ==")
        print(gen.start(timeout=180))

        print("\n== 她提出候选项目（本地 7B 生成）==")
        r = gen.generate(
            "你是凯伦，住在一间小房间里。只输出 JSON 数组，三项小项目，每项含 title 与 why。"
            "项目必须在房间里可完成、能留下一个文字工件。不要读书或浇花的固定清单。",
            "现在没有别的事。给自己提三个可以做的小项目。", max_tokens=220)
        print(r["text"][:400])
        try:
            cands = json.loads(r["text"][r["text"].find("["):r["text"].rfind("]") + 1])
            cands = [c if isinstance(c, dict) else {"title": str(c), "why": ""} for c in cands]
        except Exception:                                  # noqa: BLE001
            cands = [{"title": "写一份房间观察", "why": "模型输出不可解析时的最小项目"}]
        chosen = cands[0]
        print("选择：", chosen.get("title"))

        print("\n== 让本地模型写工件 ==")
        art = gen.generate(
            "你是凯伦。写一段 120 字以内的房间观察笔记，具体、不抒情、不提模型。",
            f"项目：{chosen.get('title')}。理由：{chosen.get('why')}", max_tokens=220)
        body = art["text"].strip()
        print(body[:200])

        print("\n== 落成项目与工件 ==")
        p = ps.create(chosen.get("title", "房间观察"), chosen.get("why", ""),
                      [{"id": "write", "tool": "workspace.write",
                        "args": {"path": "notes/observation.md", "content": body}}],
                      origin="self", artifact="notes/observation.md")
        res = ps.advance(p["id"])
        print("advance:", res["ok"], res["status"])
        path = os.path.join(rt.workspace.root, "notes/observation.md")
        print("工件:", path, os.path.getsize(path), "字节")
        print("Wiki:", ps.get(p["id"]).get("wiki"))

        print("\n== 重启后仍在 ==")
        rt.close()
        rt2 = Runtime(STATE, offline=True)
        ps2 = project.Projects(rt2, wikimod.Wiki(os.path.join(STATE, "wiki")))
        print("项目:", [(x["id"], x["status"], x["title"]) for x in ps2.list()])
        print("笔记:", [n["slug"] for n in ps2.wiki.all()])
        rt2.close()
        return 0
    finally:
        gen.stop()


if __name__ == "__main__":
    sys.exit(main())
