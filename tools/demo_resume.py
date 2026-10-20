#!/usr/bin/env python3
"""中途停止 → 重启 → 继续：跨进程的恢复演示。

用法（两个独立进程，模拟真的退出与重开）：
  python tools/demo_resume.py --state /tmp/KAREN_RESUME --phase 1
  python tools/demo_resume.py --state /tmp/KAREN_RESUME --phase 2

phase 1：建一个三步项目，只走第一步，然后进程退出（不清理任何状态）。
phase 2：重新打开同一实例，调度里那条 continue 还在，接着走完，检查工件内容。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import project as projectmod          # noqa: E402
from karen import schedule as schedmod          # noqa: E402
from karen import wiki as wikimod               # noqa: E402
from karen.runtime import Runtime               # noqa: E402


def steps_for(pid: str) -> list[dict]:
    base = "notes/mint-care.md"
    return [
        {"id": "outline", "tool": "workspace.write",
         "args": {"path": base, "content": "# 薄荷浇水观察\n\n## 现象\n土面发白。\n"}},
        {"id": "detail", "tool": "workspace.write",
         "args": {"path": base, "content": "# 薄荷浇水观察\n\n## 现象\n土面发白。\n\n## 记录\n三天前浇过，叶片还硬。\n"}},
        {"id": "conclusion", "tool": "workspace.write",
         "args": {"path": base, "content": "# 薄荷浇水观察\n\n## 现象\n土面发白。\n\n## 记录\n三天前浇过，叶片还硬。\n\n## 结论\n先不浇，明天再看叶片。\n"}},
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--phase", type=int, required=True)
    a = ap.parse_args()
    os.makedirs(a.state, exist_ok=True)

    rt = Runtime(a.state, offline=True)
    wiki = wikimod.Wiki(os.path.join(a.state, "wiki"))
    projects = projectmod.Projects(rt, wiki)
    sched = schedmod.Scheduler(rt)

    if a.phase == 1:
        p = projects.create("弄清薄荷要不要浇水", "Wiki 里标了 open：土面干湿与叶片状态的关系",
                            steps_for("x"), origin="seed", artifact="notes/mint-care.md")
        r1 = projects.advance(p["id"], max_steps=1)
        sched.add("project.advance", 0, {"action": "continue", "id": p["id"]})
        print(json.dumps({"phase": 1, "pid": p["id"], "advanced": r1,
                          "schedule": len(sched.pending()),
                          "db": os.path.join(a.state, "karen.db")}, ensure_ascii=False))
        return 0

    pend = sched.pending()
    if not pend:
        print(json.dumps({"phase": 2, "error": "没有待继续的调度项"}, ensure_ascii=False))
        return 2
    pid = json.loads(pend[0]["payload"])["id"]
    before = projects.get(pid)
    r2 = projects.advance(pid, max_steps=1)
    r3 = projects.advance(pid, max_steps=1)
    for row in sched.due():
        sched.mark(row["id"])
    after = projects.get(pid)
    art = os.path.join(rt.workspace.root, after["artifact"])
    print(json.dumps({
        "phase": 2, "pid": pid,
        "resumed_from_done": before["history"][0].get("done"),
        "steps": [r2.get("done"), r3.get("done")],
        "status": after["status"],
        "artifact_exists": os.path.exists(art),
        "artifact_tail": open(art, encoding="utf-8").read().strip().splitlines()[-1],
    }, ensure_ascii=False))
    return 0 if after["status"] == "done" else 3


if __name__ == "__main__":
    sys.exit(main())
