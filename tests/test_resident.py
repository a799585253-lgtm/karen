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


def t_feedback_preserves_state():
    d, rt = fresh()
    try:
        rt.store.conn.execute(
            "INSERT INTO affect(at,valence,arousal,control,uncertainty,relation,basis)"
            " VALUES(?,?,?,?,?,?,?)", (0.0, -0.8, 0.9, 0.2, 0.8, 0.2, "{}"))
        uid = rt.store.append("user_message", "user", "human_testimony", {"text": "谢谢"})
        resident.note_feedback(rt.store, "praise", "谢谢", uid)
        a = resident.selfstate.latest_affect(rt.store)
        check("R10 反馈不重置其它维度",
              abs(a["control"] - 0.2) < 1e-6 and abs(a["uncertainty"] - 0.79) < 1e-6
              and abs(a["valence"] - (-0.72)) < 1e-6 and abs(a["relation"] - 0.23) < 1e-6,
              f"{a['valence']:.2f}/{a['control']:.2f}/{a['uncertainty']:.2f}/{a['relation']:.2f}")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


class FakeGen:
    def __init__(self):
        self.inputs = []

    def generate(self, system, user, **kw):
        self.inputs.append(user)
        return {"text": "好的。", "seconds": 0.0}


def t_mixed_intent():
    d, rt = fresh()
    try:
        from karen.local_life import LocalChat
        chat = LocalChat(rt, FakeGen(), None, None)
        r = chat.say("谢谢，记住以后不要覆盖原文件")
        n = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM boundaries WHERE status='active'").fetchone()["c"]
        check("R11 礼貌+纠正并存：纠正仍生效", r["intent"] == "correct" and n >= 1,
              f"intent={r['intent']} boundaries={n}")
        fb = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE json_extract(payload,'$.kind')='feedback'"
        ).fetchone()["c"]
        check("R11b 夸奖记账没有被纠正吞掉", fb == 1, f"feedback={fb}")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_negation_and_dates():
    d, rt = fresh()
    try:
        rt.workspace.execute("write", "notes/a.md", {"content": "第一行够长。\n"})
        p = planner.understand("别建立索引，只告诉我索引是什么", None, rt.workspace)
        check("R12 否定句不执行索引", not p.get("capability") and p.get("unsupported"), str(p)[:80])
        p2 = planner.understand("总结2026-10-20的项目进展", None, rt.workspace)
        check("R13 日期不被当算术", p2.get("capability") != "arithmetic", str(p2)[:80])
        p3 = planner.understand("算一下 2**100", None, rt.workspace)
        check("R13b 超大指数被拒", p3.get("capability") != "arithmetic", str(p3)[:80])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_scope_and_dedupe():
    d, rt = fresh()
    try:
        rt.workspace.execute("write", "notes/specs/a.md", {"content": "第一行够长。\n"})
        p = planner.understand("给 notes/specs 建索引", "notes/specs", rt.workspace)
        check("R14 索引带范围", p.get("capability") == "index" and p["args"].get("root") == "notes/specs",
              str(p.get("args")))
        p2 = planner.understand("给 notes 去重", "notes", rt.workspace)
        check("R15 目录不能直接去重", p2.get("missing"), str(p2)[:80])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


class FakeLaya:
    def __init__(self, p):
        self.p = p

    def decide(self, state, q, **kw):
        return {"ok": True, "choice": max(self.p, key=self.p.get), "probabilities": self.p}


def t_choose_kernel():
    d, rt = fresh()
    try:
        from karen.local_life import LocalChat
        rt.workspace.execute("write", "notes/a.md", {"content": "第一行够长。\n"})
        cands = [{"title": "整理工作区资料", "why": "有新材料"}]
        weak = LocalChat(rt, FakeGen(), FakeLaya({"整理工作区资料": 0.2, "wait": 0.8}), None)
        r1 = weak.choose(cands)
        check("R16 无兴趣时证据不足→等待", r1["chosen"] is None, r1["reason"][:60])
        interests.adopt(rt.store, "资料索引", weight=0.9, origin="seed")
        strong = LocalChat(rt, FakeGen(), FakeLaya({"整理工作区资料": 0.2, "wait": 0.8}), None)
        r2 = strong.choose(cands)
        check("R17 有真实兴趣时 Laya 不拥否决权",
              r2["chosen"] is not None and "倾向等待" in r2["reason"], r2["reason"][:80])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    t_state(); t_feedback(); t_planner(); t_index_excludes_artifacts()
    t_feedback_preserves_state(); t_mixed_intent(); t_negation_and_dates()
    t_scope_and_dedupe(); t_choose_kernel()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    sys.exit(0 if FAIL == 0 else 1)
