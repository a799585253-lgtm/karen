"""居民状态、反馈记账、意图对齐与产物排除。"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from karen import flows, interests, planner, resident   # noqa: E402
from karen.runtime import Runtime                        # noqa: E402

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


def t_state():
    d, rt = fresh()
    try:
        interests.adopt(rt.store, "资料索引", origin="seed", note="合成种子")
        snap = resident.snapshot(rt.store, None)
        text = resident.digest_text(snap)
        check("R1 状态摘要含机制值与来源",
              "效价" in text and "资料索引" in text and "seed" in snap["interests"][0]["note"],
              text[:60].replace("\n", " "))
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_feedback():
    d, rt = fresh()
    try:
        uid = rt.store.append("user_message", "user", "human_testimony", {"text": "你真棒"})
        a = resident.note_feedback(rt.store, "praise", "你真棒", uid)
        b = resident.note_feedback(rt.store, "praise", "你真棒", uid)
        n = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE json_extract(payload,'$.kind')='feedback'"
        ).fetchone()["c"]
        check("R2 同一消息只记一次", a["recorded"] and not b["recorded"] and n == 1,
              f"events={n}")
        trust = rt.store.conn.execute("SELECT trust FROM relationship WHERE person='user'").fetchone()
        check("R3 夸奖只小幅改关系，不是满格", trust and 0.5 < trust["trust"] < 0.6,
              str(trust["trust"]) if trust else "none")
        uid2 = rt.store.append("user_message", "user", "human_testimony", {"text": "很烂"})
        c = resident.note_feedback(rt.store, "criticism", "很烂", uid2)
        check("R4 批评也被记录", c["recorded"] and c["delta_valence"] < 0)
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_planner():
    d, rt = fresh()
    try:
        rt.workspace.execute("write", "notes/a.md", {"content": "第一行内容足够长。\n第二行也够长。\n"})
        p = planner.understand("12*3+4 等于多少", None, rt.workspace)
        check("R5 确定性算术", p["capability"] == "arithmetic" and p["args"]["value"] == 40,
              str(p.get("args")))
        p2 = planner.understand("帮我去重", None, rt.workspace)
        check("R6 缺材料时协商", p2.get("missing"), str(p2))
        p3 = planner.understand("帮我写一部小说", None, rt.workspace)
        check("R7 超范围明确未支持", p3.get("unsupported"), str(p3.get("reason")))
        p4 = planner.understand("帮我整理 notes", "notes", rt.workspace)
        check("R8 目录摘要被识别", p4["capability"] == "summarize", str(p4))
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_index_excludes_artifacts():
    d, rt = fresh()
    try:
        rt.workspace.execute("write", "notes/spec.md", {"content": "# 需求\n资料要能查到。\n"})
        rt.workspace.execute("write", "notes/index-old.md", {"content": "# 旧索引\n不该再进来。\n"})
        rt.workspace.execute("write", "notes/dedupe-old.md", {"content": "旧去重\n不该再进来。\n"})
        flows.run_step(rt, {"tool": "text.index", "args": {"out": "notes/index-new.md"}})
        body = rt.workspace.public_text("notes/index-new.md")
        check("R9 索引不吃自己的旧产物",
              "notes/spec.md" in body and "index-old" not in body and "dedupe-old" not in body,
              body.replace("\n", " ")[:90])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    t_state(); t_feedback(); t_planner(); t_index_excludes_artifacts()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    sys.exit(0 if FAIL == 0 else 1)
