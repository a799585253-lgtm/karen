"""工作台：已登记的确定性算子 + 项目过程可追溯。"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from karen import flows, project as projectmod, wiki as wikimod  # noqa: E402
from karen.runtime import Runtime                                # noqa: E402

PASS = FAIL = 0


def check(name, cond, note=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS  {name}  {note}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {note}")


def fresh():
    d = tempfile.mkdtemp()
    return d, Runtime(d, offline=True)


def t_ops():
    d, rt = fresh()
    try:
        rt.workspace.execute("write", "notes/a.md", {"content": "# 甲\n第一行内容足够长。\n"})
        rt.workspace.execute("write", "notes/b.md",
                             {"content": "# 乙\n重复行内容一样长。\n重复行内容一样长。\n"})
        f = flows.Flow(rt, {"id": "f", "steps": [
            {"id": "idx", "tool": "text.index", "args": {"out": "notes/index.md"}},
            {"id": "ded", "tool": "text.dedupe",
             "args": {"path": "notes/b.md", "out": "notes/b-ded.md", "mode": "exact"}}]},
            os.path.join(d, "flows", "f.json"))
        r = f.run()
        check("I1 两个算子执行成功", r["ok"], str(r)[:60])
        idx = rt.workspace.execute("read", "notes/index.md").get("text") or ""
        check("I2 索引含文件与字节列", "| 文件 | 字节 | 行数 |" in idx and "notes/a.md" in idx)
        outs = {x["step"]: x["out"] for x in f.state["log"]}
        check("I3 去重回执是真实计数",
              outs["ded"]["before"] == 3 and outs["ded"]["dropped"] == 1,
              json.dumps(outs["ded"], ensure_ascii=False))
        check("I4 未获准工具仍被拒", _reject(rt, d))
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


def _reject(rt, d) -> bool:
    f = flows.Flow(rt, {"id": "bad", "steps": [
        {"id": "x", "tool": "shell.exec", "args": {"cmd": "id"}}]},
        os.path.join(d, "flows", "bad.json"))
    r = f.run()
    return (not r["ok"]) and "未获准" in r["error"]


BODY = ("# 说明\n\n## 现象\n资料没有索引，四份文件散在 notes/specs 下，查找只能靠翻文件。\n\n"
        "## 依据\n目录列表显示四份需求文档没有统一入口，重复内容出现两次。\n\n"
        "## 结论\n先建索引，再按关键词检索；重复行按规范化去重处理。\n")


def t_provenance():
    d, rt = fresh()
    try:
        wiki = wikimod.Wiki(os.path.join(d, "wiki"))
        ps = projectmod.Projects(rt, wiki)
        steps = [
            {"id": "w1", "tool": "workspace.write",
             "args": {"path": "notes/body.md", "content": BODY}},
            {"id": "w2", "tool": "workspace.write",
             "args": {"path": "notes/body.md", "content": BODY + "\n补充：索引要标字节数。\n"}},
        ]
        p = ps.create("建索引", "资料没有索引", steps,
                      origin="user_request", artifact="notes/body.md",
                      sources=[{"path": "notes/a.md", "version": "seed-1"}])
        check("I5 初始阶段是 idea 且有来源", p["stage"] == "idea" and p["sources"])
        r = ps.advance(p["id"], max_steps=1)
        check("I6 只走一步时是 prototype", r.get("partial") and ps.get(p["id"])["stage"] == "prototype",
              ps.get(p["id"])["stage"])
        r2 = ps.advance(p["id"])
        p2 = ps.get(p["id"])
        check("I7 完成后是 verified 且有回执",
              p2["status"] == "done" and p2["stage"] == "verified"
              and p2["result"]["receipts"], str(p2.get("result"))[:60])
        check("I8 来源与下一步字段存在", "sources" in p2 and "next_steps" in p2)
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


def t_no_default_life():
    d, rt = fresh()
    try:
        wiki = wikimod.Wiki(os.path.join(d, "wiki"))
        ps = projectmod.Projects(rt, wiki)
        check("I9 空实例不凭空造候选", ps.propose() == [], str(ps.propose()))
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    t_ops()
    t_provenance()
    t_no_default_life()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    sys.exit(0 if FAIL == 0 else 1)
