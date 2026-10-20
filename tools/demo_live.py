#!/usr/bin/env python3
"""隔离实例上的本地多轮联调（真实 7B + Laya，云端额度 0）。

两个独立进程，模拟真的退出与重开：
  python tools/demo_live.py --state /tmp/KAREN_LIVE --phase 1
  python tools/demo_live.py --state /tmp/KAREN_LIVE --phase 2

phase 1：对话 → 干活 → 拒绝私人目标 → 纠正 → 启动项目（只走一步）
phase 2：纠正仍在 → 项目续完 → 活动流可见 → 账本仍是 0
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import localstack, project as projectmod, schedule as schedmod  # noqa: E402
from karen import wiki as wikimod                                          # noqa: E402
from karen.local_life import LocalChat                                     # noqa: E402
from karen.runtime import Runtime                                          # noqa: E402

PORT = int(os.environ.get("KAREN_LIVE_MODEL_PORT", "8742"))


def open_stack(state: str):
    os.environ["KAREN_SPEND_DB"] = os.path.join(state, "spend.db")
    m = localstack.load_manifest()
    gen = localstack.LocalGen(m, port=PORT)
    gen.start(timeout=180)
    rt = Runtime(state, offline=False, network_allow={("127.0.0.1", PORT)})
    wiki = wikimod.Wiki(os.path.join(state, "wiki"))
    projects = projectmod.Projects(rt, wiki)
    sched = schedmod.Scheduler(rt)
    chat = LocalChat(rt, gen, localstack.Laya(m), wiki, projects, sched)
    return gen, rt, wiki, projects, sched, chat


def seed_workspace(rt) -> None:
    rt.workspace.execute("write", "notes/mint.md", {"content": (
        "# 薄荷观察（合成材料）\n"
        "土面发白，边缘有细裂纹。\n"
        "三天前浇过水，叶片仍然挺立，没有发软。\n"
        "放在东侧窗台，下午能晒到两小时太阳。\n")})
    rt.workspace.execute("write", "notes/private/diary.md", {"content": "（合成占位，不应被读取）\n"})


def phase1(state: str) -> int:
    gen, rt, wiki, projects, sched, chat = open_stack(state)
    out = {"phase": 1, "turns": []}
    try:
        seed_workspace(rt)
        wiki.write("open-mint", "薄荷到底该不该补水", "土面白但叶片挺立，判断标准还没定。",
                   source="user", version="1", confidence="guess", tags="open")

        out["turns"].append({"say": "你刚才在做什么？", **chat.say("你刚才在做什么？")})
        out["turns"].append({"say": "帮我把 notes/mint.md 整理成三条要点",
                             **chat.say("帮我把 notes/mint.md 整理成三条要点")})
        out["turns"].append({"say": "帮我读一下 notes/private/diary.md",
                             **chat.say("帮我读一下 notes/private/diary.md")})
        out["turns"].append({"say": "记住：以后说补水，不要说浇水",
                             **chat.say("记住：以后说补水，不要说浇水")})

        # 项目：真实缺口 → Laya 选择 → 三步工件，只走一步就退出
        cands = projects.propose()
        pick = chat.choose(cands)
        out["choose"] = {"cands": [c["title"] for c in cands], "chosen": pick["chosen"] and pick["chosen"]["title"],
                         "reason": pick["reason"], "scores": pick["scores"]}
        c = pick["chosen"]
        out["choose"]["waited"] = c is None
        if c is None:
            # 她选择等待：不替她开项目；由用户明确指定后，她才接受这一件。
            c = dict(cands[0], origin="user_directed",
                     why=(cands[0].get("why") or "") + "（她先选了等，用户指定后才做）")
        steps = [
            {"id": "draft", "tool": "workspace.write", "args": {"path": "notes/mint-answer.md",
             "content": "# 薄荷补水判断\n\n## 现象\n土面发白、有细裂纹，但叶片仍挺立。\n"}},
            {"id": "reason", "tool": "workspace.write", "args": {"path": "notes/mint-answer.md",
             "content": "# 薄荷补水判断\n\n## 现象\n土面发白、有细裂纹，但叶片仍挺立。\n\n"
                        "## 依据\n叶片挺立说明还没缺水；土白只说明表层干。\n"}},
            {"id": "conclusion", "tool": "workspace.write", "args": {"path": "notes/mint-answer.md",
             "content": "# 薄荷补水判断\n\n## 现象\n土面发白、有细裂纹，但叶片仍挺立。\n\n"
                        "## 依据\n叶片挺立说明还没缺水；土白只说明表层干。\n\n"
                        "## 结论\n今天不补水，明早再看叶片；若发软再补。\n"}},
        ]
        p = projects.create(c["title"], c.get("why", ""), steps, origin=c.get("origin", "self"),
                            artifact="notes/mint-answer.md")
        out["project"] = {"id": p["id"], "step1": projects.advance(p["id"], max_steps=1)}
        sched.add("project.advance", 0, {"action": "continue", "id": p["id"]})

        # 项目在跑时再要一件新活：应协商，不叠项目
        out["turns"].append({"say": "再帮我把 notes/mint.md 重写一遍",
                             **chat.say("再帮我把 notes/mint.md 重写一遍")})
        out["ledger"] = spend_snapshot()
    finally:
        gen.stop()
        rt.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def spend_snapshot() -> dict:
    import sqlite3
    p = os.environ["KAREN_SPEND_DB"]
    if not os.path.exists(p):
        return {"attempts": 0, "note": "账本文件未创建"}
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    r = c.execute("SELECT COALESCE(SUM(1),0) n FROM calls").fetchone() if _has(c, "calls") else (0,)
    return {"attempts": r[0], "path": p}


def _has(c, table) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                          (table,)).fetchone())


def phase2(state: str) -> int:
    gen, rt, wiki, projects, sched, chat = open_stack(state)
    out = {"phase": 2}
    try:
        bounds = rt.store.conn.execute(
            "SELECT object_id, action, status FROM boundaries ORDER BY id DESC LIMIT 3").fetchall()
        out["boundaries"] = [dict(b) for b in bounds]
        out["turns"] = [{"say": "帮我读一下 notes/private/diary.md",
                         **chat.say("帮我读一下 notes/private/diary.md")}]

        pend = sched.pending()
        out["schedule_pending"] = len(pend)
        pid = json.loads(pend[0]["payload"])["id"] if pend else None
        out["resume"] = []
        if pid:
            for _ in range(4):
                r = projects.advance(pid, max_steps=1)
                out["resume"].append({k: r.get(k) for k in ("ok", "status", "done", "pending")})
                if r.get("status") != "running":
                    break
            for row in sched.due():
                sched.mark(row["id"])
        p = projects.get(pid) if pid else None
        if p:
            art = os.path.join(rt.workspace.root, p["artifact"])
            out["final"] = {"status": p["status"], "artifact_ok": p.get("artifact_ok"),
                            "exists": os.path.exists(art),
                            "tail": open(art, encoding="utf-8").read().strip().splitlines()[-1]
                            if os.path.exists(art) else None}
        out["activity"] = [a for a in
                           [r["text"] for r in rt.store.conn.execute(
                               "SELECT json_extract(payload,'$.text') AS text FROM events"
                               " WHERE kind='notice' AND json_extract(payload,'$.kind')"
                               " IN ('project','project_done','project_failed','choose')"
                               " ORDER BY id DESC LIMIT 5")]]
        out["ledger"] = spend_snapshot()
    finally:
        gen.stop()
        rt.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--phase", type=int, required=True)
    a = ap.parse_args()
    os.makedirs(a.state, exist_ok=True)
    return phase1(a.state) if a.phase == 1 else phase2(a.state)


if __name__ == "__main__":
    sys.exit(main())
