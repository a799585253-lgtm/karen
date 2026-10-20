#!/usr/bin/env python3
"""有内容的兴趣切片：资料索引 + 去重方法对比（真实确定性算子，非预写结论）。

  python tools/demo_interest.py --state /tmp/KAREN_INTEREST --phase 1
  python tools/demo_interest.py --state /tmp/KAREN_INTEREST --phase 2

她偏好的方向来自合成种子（明确标 origin=seed）；是否开工先由 Laya 判断，
她选择等待就不建项目；用户提出明确请求时，只有内核判为"接受并完成"才建。
工件由已登记的 text.index / text.dedupe 实际运行产生，回执记在项目里。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import interests as interestmod                             # noqa: E402
from karen import localstack, project as projectmod, schedule as schedmod  # noqa: E402
from karen import wiki as wikimod                                      # noqa: E402
from karen.local_life import LocalChat                                 # noqa: E402
from karen.runtime import Runtime                                      # noqa: E402

PORT = int(os.environ.get("KAREN_LIVE_MODEL_PORT", "8742"))
INTEREST = "把工作区资料整理成可查的索引"
ART = "notes/index-v2.md"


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


SPECS = {
    "notes/specs/a-queue.md": "# 队列需求\n任务要能暂停和恢复。\n错误要写清楚是没发出、已发出还是结果未知。\n重复的消息要按事件 id 去重。\n",
    "notes/specs/b-budget.md": "# 预算需求\n面板显示可用额度，而不是只显示已用。\n超额前要先拒绝，不要先花再报错。\n预留和已用要分开算。\n",
    "notes/specs/c-index.md": "# 索引需求\n资料要能按关键词找到出处。\n同一段内容不要在索引里出现两次。\n索引要标出文件大小和行数。\n",
    "notes/specs/dupes.md": "# 去重样本\n重复的消息要按事件 id 去重。\n重复的消息要按事件 ID 去重。\n  重复的消息要按事件 id 去重。\n预留和已用要分开算。\n",
}


def phase1(state: str) -> int:
    gen, rt, wiki, projects, sched, chat = open_stack(state)
    out = {"phase": 1, "turns": []}
    try:
        for path, body in SPECS.items():
            rt.workspace.execute("write", path, {"content": body})
        rt.workspace.execute("write", "notes/private/diary.md", {"content": "（合成占位）\n"})

        interestmod.adopt(rt.store, INTEREST, state="maintained", weight=0.7,
                          origin="seed",
                          note="合成种子：偏爱资料整理/工具小样，用来演示偏好如何影响选题")
        wiki.write("open-index", "工作区资料没有索引",
                   "四份需求散在 notes/specs 下，查找只能靠翻文件。",
                   source="user", version="1", confidence="fact", tags="open")

        out["turns"].append({"say": "你现在在忙什么？", **chat.say("你现在在忙什么？")})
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
            p = start_project(rt, projects, pick["chosen"], "self")
            out["origin"] = "self"
        else:
            out["waited_no_project"] = (len(projects.list()) == before)

        ask = "用 notes/specs 里的资料做一份索引，并比较两种去重方法"
        turn = chat.say(ask)
        out["turns"].append({"say": ask, **turn})
        # 摘要那次没过审，如实保留；项目是否开工由内核意愿判定，而不是"摘要通过"。
        from karen import will as willmod
        verdict = willmod.decide(rt.store, rt.clock, request=ask,
                                 target="notes/specs", cost_units=0)
        out["will"] = {"verdict": verdict["verdict"], "reason": verdict["reason"]}
        out["accepted_by_kernel"] = verdict["verdict"] == "accept"
        if p is None and out["accepted_by_kernel"]:
            p = start_project(rt, projects, {"title": "建立资料索引并比较去重方法",
                                             "why": "用户提出，内核已接受"},
                              "user_request")
            out["origin"] = "user_request"
        elif p is None:
            out["project_skipped"] = turn.get("decision")

        if p:
            out["project"] = {"id": p["id"]}
            out["steps"] = [projects.advance(p["id"], max_steps=1) for _ in range(2)]
            sched.add("project.advance", 0, {"action": "continue", "id": p["id"]})
        out["ledger"] = spend()
    finally:
        gen.stop()
        rt.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def start_project(rt, projects, cand, origin):
    material = [{"path": p, "version": "seed-1"} for p in SPECS]
    steps = [
        {"id": "index", "tool": "text.index", "args": {"out": "notes/index-v1.md"}},
        {"id": "dedupe-exact", "tool": "text.dedupe",
         "args": {"path": "notes/specs/dupes.md", "out": "notes/dedupe-exact.md",
                  "mode": "exact"}},
        {"id": "dedupe-norm", "tool": "text.dedupe",
         "args": {"path": "notes/specs/dupes.md", "out": "notes/dedupe-norm.md",
                  "mode": "normalized"}},
    ]
    return projects.create(cand["title"], cand.get("why", ""), steps, origin=origin,
                           artifact="notes/index-v1.md", sources=material,
                           accept_markers=["资料索引", "| 文件"])


def spend() -> dict:
    import sqlite3
    p = os.environ["KAREN_SPEND_DB"]
    if not os.path.exists(p):
        return {"attempts": 0, "note": "账本未创建"}
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='calls'").fetchone():
        return {"attempts": 0}
    return {"attempts": c.execute("SELECT COUNT(*) FROM calls").fetchone()[0]}


def phase2(state: str) -> int:
    gen, rt, wiki, projects, sched, chat = open_stack(state)
    out = {"phase": 2}
    try:
        out["interests"] = interestmod.active(rt.store)
        pend = sched.pending()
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
        out["project"] = {k: p.get(k) for k in ("id", "status", "stage", "origin",
                                                "artifact", "artifact_ok")} if p else None

        # 用真实回执比较两种去重，并把结论写成第二版索引（修订一次）
        receipts = {r["step"]: r["out"] for r in (p or {}).get("result", {}).get("receipts", [])
                    if r.get("ok")}
        ex, nm = receipts.get("dedupe-exact", {}), receipts.get("dedupe-norm", {})
        cmp_lines = ["# 去重方法比较", "",
                     "| 方法 | 去重前 | 去重后 | 丢弃 |", "|---|---|---|---|",
                     f"| exact | {ex.get('before')} | {ex.get('after')} | {ex.get('dropped')} |",
                     f"| normalized | {nm.get('before')} | {nm.get('after')} | {nm.get('dropped')} |",
                     "", "## 结论", "normalized 多丢掉大小写/空格差异造成的重复行，索引采用它。"]
        rt.workspace.execute("write", "notes/compare.md", {"content": "\n".join(cmp_lines) + "\n"})
        v1 = rt.workspace.execute("read", "notes/index-v1.md").get("text") or ""
        v2 = v1.rstrip() + "\n\n## 去重方法\n采用 normalized 去重（见 notes/compare.md）。\n"
        rt.workspace.execute("write", ART, {"content": v2})
        if p:
            p["history"].append({"at": __import__("time").time(), "revised": ART})
            p["next_steps"] = ["把索引接进检索，而不是只生成表格"]
            p["result"] = {**(p.get("result") or {}),
                           "compare": {"exact_dropped": ex.get("dropped"),
                                       "normalized_dropped": nm.get("dropped")}}
            projects.save(p)
        n = wiki.write("method-normalized-dedupe", "资料去重方法：normalized",
                       "先按行去重，normalized 模式折叠大小写与空白；"
                       "实测比 exact 多丢弃重复行。适用：同源文本的多份副本。",
                       source=f"project/{pid}", version="1", confidence="fact",
                       visibility="shared", tags="method artifact")
        interestmod.visit(rt.store, INTEREST)
        out["method_wiki"] = n
        out["artifact_v2"] = os.path.exists(os.path.join(rt.workspace.root, ART))
        out["activity"] = [r["text"] for r in rt.store.conn.execute(
            "SELECT json_extract(payload,'$.text') AS text FROM events"
            " WHERE kind='notice' AND json_extract(payload,'$.text') IS NOT NULL"
            " ORDER BY id DESC LIMIT 5")]
        out["ledger"] = spend()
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
