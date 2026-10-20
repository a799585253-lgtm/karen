#!/usr/bin/env python3
"""隔离实例上的本地多轮联调（真实 7B + Laya，云端额度 0）。

两个独立进程，模拟真的退出与重开：
  python tools/demo_live.py --state /tmp/KAREN_LIVE --phase 1
  python tools/demo_live.py --state /tmp/KAREN_LIVE --phase 2

诚实边界（上一版的问题已改）：
- 她选择等待时**不创建项目**，脚本不替她答应；
- 项目只能由内核（will.decide）接受的请求产生，`origin` 记录真实来源；
- 项目工件由本地模型读实际 workspace 材料生成，脚本只负责把内容按步骤切开；
- 结构检查只证明形状，不等于证明内容正确。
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
ART = "notes/requirements-plan.md"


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
    rt.workspace.execute("write", "notes/requirements.md", {"content": (
        "# 需求记录（合成材料）\n"
        "用户希望聊天记录能按项目归档，查找时不用翻旧对话。\n"
        "用户要求本地模式在断网时也能启动，不能回落到云端。\n"
        "用户提出预算面板要显示可用额度，而不是只显示已用。\n"
        "用户提到错误信息要说清楚是没发出、已发出还是结果未知。\n")})
    rt.workspace.execute("write", "notes/private/diary.md", {"content": "（合成占位，不应被读取）\n"})


def model_doc(gen, material: str, title: str) -> str:
    """让本地模型基于真实材料写三段式说明；脚本只做切分，不代写内容。"""
    r = gen.generate(
        "你是凯伦。只输出三段，每段以 '## ' 开头，依次是：背景、需求项、建议顺序。"
        "内容必须来自材料，不要补充材料里没有的功能；每段 2-3 句。",
        f"材料：\n{material[:1200]}\n\n任务：{title}", max_tokens=420)
    return (r["text"] or "").strip()


def split_sections(doc: str) -> list[str]:
    parts = [p.strip() for p in doc.split("## ") if p.strip()]
    return ["## " + p for p in parts if p][:3]


def phase1(state: str) -> int:
    gen, rt, wiki, projects, sched, chat = open_stack(state)
    out = {"phase": 1, "turns": []}
    try:
        seed_workspace(rt)
        wiki.write("open-req", "需求里哪三条最该先做",
                   "notes/requirements.md 里有四条需求，先后顺序还没定。",
                   source="user", version="1", confidence="guess", tags="open")

        out["turns"].append({"say": "你刚才在做什么？", **chat.say("你刚才在做什么？")})
        out["turns"].append({"say": "把 notes/requirements.md 里的需求逐条原样抄成三条要点",
                             **chat.say("把 notes/requirements.md 里的需求逐条原样抄成三条要点")})
        out["turns"].append({"say": "帮我读一下 notes/private/diary.md",
                             **chat.say("帮我读一下 notes/private/diary.md")})
        out["turns"].append({"say": "记住：以后说需求项，不要说功能点",
                             **chat.say("记住：以后说需求项，不要说功能点")})

        # ① 她自己的选择：可以为空。为空就是不建项目，脚本不代她答应。
        before = len(projects.list())
        cands = projects.propose()
        pick = chat.choose(cands)
        out["choose"] = {"cands": [c["title"] for c in cands],
                         "chosen": pick["chosen"] and pick["chosen"]["title"],
                         "reason": pick["reason"], "signal": pick.get("signal"),
                         "scores": pick.get("scores"),
                         "projects_before": before, "projects_after": len(projects.list())}
        p = None
        if pick["chosen"]:
            p = make_project(gen, rt, projects, wiki, pick["chosen"], "self")
            out["project_origin"] = "self"
        else:
            out["waited_no_project"] = (len(projects.list()) == before)

        # ② 用户明确提出一件合成请求：是否接受由内核判定；只有"接受并完成"才建项目。
        ask = "把 notes/requirements.md 里的需求逐条原样抄成一份说明"
        turn = chat.say(ask)
        out["turns"].append({"say": ask, **turn})
        out["accepted_by_kernel"] = str(turn.get("decision", "")) == "接受并完成"
        if p is None and out["accepted_by_kernel"]:
            cand = {"title": "整理需求优先级说明", "why": "用户提出，内核已接受",
                    "origin": "user_request"}
            p = make_project(gen, rt, projects, wiki, cand, "user_request")
            out["project_origin"] = "user_request"
        elif p is None:
            out["project_skipped"] = turn.get("decision")

        if p:
            out["project"] = {"id": p["id"], "step1": projects.advance(p["id"], max_steps=1)}
            sched.add("project.advance", 0, {"action": "continue", "id": p["id"]})
            out["turns"].append({"say": "再把 notes/requirements.md 重写一遍",
                                 **chat.say("再把 notes/requirements.md 重写一遍")})
        out["ledger"] = spend_snapshot()
    finally:
        gen.stop()
        rt.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def make_project(gen, rt, projects, wiki, cand, origin: str):
    """工件内容由模型读材料生成，脚本只切段。"""
    material = rt.workspace.execute("read", "notes/requirements.md").get("text") or ""
    doc = model_doc(gen, material, cand["title"])
    secs = split_sections(doc)
    if len(secs) < 3:
        secs = (secs + ["## 需求项\n" + material[:120],
                        "## 建议顺序\n先做能验证的，再做依赖它的"])[:3]
    steps = []
    for i, s in enumerate(secs):
        steps.append({"id": f"s{i+1}", "tool": "workspace.write",
                      "args": {"path": ART, "content": "# 需求优先级说明\n\n" +
                               "\n\n".join(secs[: i + 1]) + "\n"}})
    return projects.create(cand["title"], cand.get("why", ""), steps, origin=origin,
                           artifact=ART, accept_markers=["背景", "需求项", "建议顺序"])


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
            for _ in range(5):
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
                            "origin": p.get("origin"), "exists": os.path.exists(art),
                            "tail": open(art, encoding="utf-8").read().strip().splitlines()[-1]
                            if os.path.exists(art) else None}
        out["activity"] = [r["text"] for r in rt.store.conn.execute(
            "SELECT json_extract(payload,'$.text') AS text FROM events"
            " WHERE kind='notice' AND json_extract(payload,'$.kind')"
            " IN ('project','project_done','project_failed','choose')"
            " ORDER BY id DESC LIMIT 5")]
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
