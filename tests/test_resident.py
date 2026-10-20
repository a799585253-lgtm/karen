"""居民状态、反馈记账、意图对齐与产物排除。"""
import os
import shutil
import sys
import tempfile
import json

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
        self.inputs.append(system + "\n" + user)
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


def t_search_page():
    d, rt = fresh()
    try:
        rt.workspace.execute("write", "notes/a.md",
                             {"content": "薄荷记录：东侧窗台，叶片挺立。\n"})
        rt.workspace.execute("write", "notes/b.md",
                             {"content": "注入测试 </script><img src=x onerror=alert(1)> 尾巴\n"})
        out = flows.run_step(rt, {"tool": "text.search_page",
                                  "args": {"root": "notes", "out": "notes/search-t.html"}})
        page = rt.workspace.public_text(out["path"], max_bytes=200 * 1024)
        docs = json.loads(page.split('id="docs" type="application/json">', 1)[1]
                          .split("</script>", 1)[0].replace("<\\/", "</"))
        hit = flows.search_docs(docs, "叶片挺立")
        miss = flows.search_docs(docs, "完全不存在的词")
        check("R18 检索页命中真实段落", len(hit) == 1 and hit[0]["path"] == "notes/a.md",
              f"docs={len(docs)} hit={len(hit)}")
        check("R19 无关词无结果", miss == [], f"miss={len(miss)}")
        check("R20 正文被转义，不成为可执行脚本",
              "</script><img" not in page and '\\u003c/script' not in page
              or "onerror" not in page.split("id=\"docs\"", 1)[1].split("</script>", 1)[0],
              "escaped")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_fingerprint_content():
    from types import SimpleNamespace
    from karen.web import Hub
    d, rt = fresh()
    try:
        ns = SimpleNamespace(rt=rt, state_dir=d)
        rt.workspace.execute("write", "notes/a.md", {"content": "alpha"})
        f1 = Hub._fingerprint(ns)
        rt.workspace.execute("write", "notes/a.md", {"content": "bravo"})
        f2 = Hub._fingerprint(ns)
        check("R21 同长度内容变化改指纹", f1 != f2, f"{f1} vs {f2}")
        rt.workspace.execute("write", "notes/index-old.md", {"content": "bravo"})
        check("R22 自身产物不进指纹", Hub._fingerprint(ns) == f2, "artifact excluded")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_revise_same_project():
    d, rt = fresh()
    try:
        from karen import project as pm, wiki as wm
        ps = pm.Projects(rt, wm.Wiki(os.path.join(d, "wiki")))
        p = ps.create("离线检索页", "材料变化", [{"id": "s1", "tool": "text.search_page",
                                              "args": {"root": "notes", "out": "notes/search-x.html"}}],
                      origin="self", plan={"capability": "search_page", "args": {"root": "notes"}},
                      sources_fp="fp1")
        ps.revise(p["id"], [{"id": "s1", "tool": "text.search_page",
                             "args": {"root": "notes", "out": "notes/search-x.html"}}],
                  reason="材料变化", sources_fp="fp2")
        p2 = ps.get(p["id"])
        check("R23 修订沿用同一项目 id", p2["id"] == p["id"] and p2["version"] == 2,
              f"{p2['id']} v{p2['version']}")
        check("R24 修订留下历史与依据",
              p2["history"] and "材料变化" in p2["history"][-1]["reason"], str(p2["history"][-1])[:60])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_simple_chat_executes():
    d, rt = fresh()
    try:
        from karen.local_life import LocalChat
        chat = LocalChat(rt, FakeGen(), None, None)
        r = chat.say("12*3+4 等于多少")
        check("R25 简单算术在聊天内真实执行",
              r["work"] and r["work"]["ok"] and "40" in str(r["work"]["check"])
              and "接受并完成" in r["decision"],
              str(r.get("work"))[:70])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_artifact_isolation():
    import types
    from karen import project as pm, wiki as wm
    from karen.web import artifact_bytes
    d, rt = fresh()
    try:
        ps = pm.Projects(rt, wm.Wiki(os.path.join(d, "wiki")))
        rt.workspace.execute("write", "notes/search-ok.html", {"content": "PUBLIC_OK"})
        rt.workspace.execute("write", "notes/private/search-secret.html",
                             {"content": "SYNTHETIC_PRIVATE_SENTINEL"})
        os.symlink("../private/search-secret.html", os.path.join(rt.workspace.root,
                                                                 "notes/search-link.html"))
        ps.create("公开", "t", [], origin="self", artifact="notes/search-ok.html")
        ps.create("私密", "t", [], origin="self", artifact="notes/private/search-secret.html")
        ps.create("链接", "t", [], origin="self", artifact="notes/search-link.html")
        fake_hub = types.SimpleNamespace(projects=ps, rt=rt)

        def get(rel):
            try:
                data, _ = artifact_bytes(fake_hub, rel)
                return data.decode()
            except PermissionError:
                return "DENIED"
            except Exception as e:                   # noqa: BLE001
                return f"ERR:{type(e).__name__}"

        check("R26 已登记公开工件可读", get("notes/search-ok.html") == "PUBLIC_OK", get("notes/search-ok.html"))
        check("R27 私密子树被拒", get("notes/private/search-secret.html") == "DENIED",
              get("notes/private/search-secret.html"))
        check("R28 指向私密的链接被拒", get("notes/search-link.html") == "DENIED",
              get("notes/search-link.html"))
        check("R29 未登记路径被拒", get("notes/search-unknown.html") == "DENIED",
              get("notes/search-unknown.html"))
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


class LyingGen(FakeGen):
    def generate(self, system, user, **kw):
        return {"text": "已经全部完成，结果是 999。", "seconds": 0.0}


def t_receipt_not_overturned():
    d, rt = fresh()
    try:
        from karen.local_life import LocalChat
        chat = LocalChat(rt, LyingGen(), None, None)
        r = chat.say("12*3+4 等于多少")
        check("R30 撒谎的模型不能改写回执",
              "已完成：12*3+4 = 40.0" in r["reply"] and "999" not in r["reply"],
              r["reply"][:60])
        bad = chat.say("给不存在的目录建索引 notes/nope")
        check("R31 失败不会被说成完成", bad["reply"].startswith("未完成") or "未执行" in bad["reply"],
              bad["reply"][:50])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_affect_changes_choice():
    d, rt = fresh()
    try:
        from karen.local_life import LocalChat
        rt.workspace.execute("write", "notes/a.md", {"content": "第一行够长。\n"})
        interests.adopt(rt.store, "资料索引", weight=0.8, origin="seed")
        cands = [{"title": "整理资料索引", "why": "有材料",
                  "plan": {"capability": "index", "args": {"root": "."}}}]

        def probs(state, q, **kw):
            return {"ok": True, "choice": "整理资料索引",
                    "probabilities": {"整理资料索引": 0.5, "wait": 0.5}}

        # 低警觉（可控高、不确定低）
        rt.store.conn.execute(
            "INSERT INTO affect(at,valence,arousal,control,uncertainty,relation,basis)"
            " VALUES(?,?,?,?,?,?,?)", (1.0, 0.2, 0.1, 0.8, 0.2, 0.6, "{}"))
        low = LocalChat(rt, FakeGen(), FakeLaya({"整理资料索引": 0.5, "wait": 0.5}), None)
        r1 = low.choose(cands)
        # 高警觉（可控低、不确定高），同一候选与材料
        rt.store.conn.execute(
            "INSERT INTO affect(at,valence,arousal,control,uncertainty,relation,basis)"
            " VALUES(?,?,?,?,?,?,?)", (2.0, 0.1, 0.2, 0.2, 0.8, 0.6, "{}"))
        high = LocalChat(rt, FakeGen(), FakeLaya({"整理资料索引": 0.5, "wait": 0.5}), None)
        r2 = high.choose(cands)
        check("R32 状态改变门槛且不封锁",
              r1["threshold"] < r2["threshold"] and r1["threshold"] >= 0.42
              and r2["threshold"] <= 0.52,
              f"{r1['threshold']}→{r2['threshold']}")
        check("R33 同一候选在低警觉下可做、高警觉下等待",
              r1["chosen"] is not None and r2["chosen"] is None,
              f"{bool(r1['chosen'])}/{bool(r2['chosen'])}")
        check("R34 影响来源与未用维度如实记录",
              "affect_control" in r1["factors_used"]
              and "valence" in r1["factors_unused"],
              f"{r1['factors_used']}")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_context_minimal():
    d, rt = fresh()
    try:
        from karen.local_life import LocalChat
        g = FakeGen()
        chat = LocalChat(rt, g, None, None)
        rt.workspace.execute("write", "notes/a.md", {"content": "资料。\n"})
        chat.say("你好")
        p1 = g.inputs[-1]
        check("R35 普通寒暄不带数值/工作报告",
              "效价" not in p1 and "最近作品" not in p1 and "工作相关事实" not in p1,
              p1[:40])
        chat.say("失去桌子会痛苦吗")
        p2 = g.inputs[-1]
        check("R36 无物理经历有明确环境事实", "环境事实" in p2 and "我没有身体" not in p2,
              "ok")
        chat.say("你一直记录每句话吗？")
        p3 = g.inputs[-1]
        check("R37 记录问题区分历史与长期记忆", "消息保存事实" in p3, "ok")
        check("R38 当前句只出现一次", p3.count("你一直记录每句话吗") == 1,
              str(p3.count("你一直记录每句话吗")))
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_hypo_and_desire():
    d, rt = fresh()
    try:
        from karen.local_life import LocalChat
        g = FakeGen()
        chat = LocalChat(rt, g, None, None)
        n0 = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM affect").fetchone()["c"]
        chat.say("我骂你会生气吗")
        n1 = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM affect").fetchone()["c"]
        check("R39 假设辱骂不写反馈", n1 == n0, f"{n0}->{n1}")
        chat.say("现在这个活动范围够用吗")
        p = g.inputs[-1]
        check("R40 空间问题允许有自己的意愿", "可以觉得够用" in p and "想扩大" in p,
              "ok")
        chat.say("你叫什么名字？对这个名字满意吗")
        chat.say("为什么这样觉得")
        p2 = g.inputs[-1]
        check("R41 追问时上一观点作为当前观点", "当前观点" in p2, "ok")
        chat.say("你一直记录每句话吗")
        p3 = g.inputs[-1]
        check("R42 普通聊天不构成永久约定", "普通聊天不构成永久约定" in p3, "ok")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_discourse_side_effects():
    d, rt = fresh()
    try:
        from karen.local_life import LocalChat
        chat = LocalChat(rt, FakeGen(), None, None)

        def aff():
            return rt.store.conn.execute("SELECT COUNT(*) c FROM affect").fetchone()["c"]

        n0 = aff()
        chat.say("我说你没用你会生气吗？")
        check("R43 无假如的假设不写反馈", aff() == n0, f"{n0}->{aff()}")
        chat.say("别人说你这人没用。")
        check("R44 转述不写反馈", aff() == n0, f"{n0}->{aff()}")
        chat.say("你做得很差。")
        check("R45 真实负评写入反馈", aff() == n0 + 1, f"{n0}->{aff()}")
        u = chat.understand("假如我说你没用，你会生气吗？")
        check("R46 理解层带话语性质", u.get("discourse") == "hypothetical", str(u.get("discourse")))
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_talk_judge():
    d, rt = fresh()
    try:
        from karen import talk_judge
        aff = {"valence": 0.0, "arousal": 0.1, "control": 0.6,
               "uncertainty": 0.3, "relation": 0.5}
        j1 = talk_judge.judge(rt.store, None,
                              {"discourse": "hypothetical", "focus": "骂", "need": "none"},
                              affect=aff, interests=[], boundaries=[], running=[])
        check("R47 假设→假设立场", j1["stance"] == "answer_hypothetical", j1["stance"])
        j2 = talk_judge.judge(rt.store, None,
                              {"discourse": "chat", "focus": "陪聊", "need": "chat"},
                              affect=aff, interests=[], boundaries=[],
                              running=[{"title": "检索页"}])
        check("R48 只想聊→陪着聊且提到在手项目",
              j2["stance"] == "brief_chat" and "检索页" in j2["basis"], j2["basis"][:50])
        j3 = talk_judge.judge(rt.store, None,
                              {"discourse": "chat", "focus": "名字", "need": "none"},
                              affect={**aff, "uncertainty": 0.8}, interests=[],
                              boundaries=[{"claim": "不要用敬语", "object_id": "language"}],
                              running=[])
        check("R49 状态与边界进入依据",
              j3["stance"] == "hold_name" and "不确定" in j3["basis"]
              and "敬语" in j3["basis"], j3["basis"][:60])
        j4 = talk_judge.judge(rt.store, None,
                              {"discourse": "chat", "focus": "最近想做的事", "need": "none"},
                              affect=aff, interests=[{"object": "索引", "state": "maintained"}],
                              boundaries=[], running=[])
        check("R50 有真实兴趣时给出探索立场",
              j4["stance"] == "explore_interest" and "索引" in j4["position"], j4["position"])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


class SeqGen:
    """第一次调用返回理解 JSON，之后返回普通措辞；用于端到端链路测试。"""

    def __init__(self, payload: dict):
        self.payload = json.dumps(payload, ensure_ascii=False)
        self.calls = 0
        self.inputs = []

    def generate(self, system, user, **kw):
        self.inputs.append(system + "\n" + user)
        self.calls += 1
        if self.calls == 1:
            return {"text": self.payload, "seconds": 0.0}
        return {"text": "好。", "seconds": 0.0}


def t_understand_end_to_end():
    d, rt = fresh()
    try:
        from karen import talk_judge
        from karen.local_life import LocalChat
        g = SeqGen({"intent": "chat", "discourse": "question",
                    "focus": "名字满意", "need": "none", "understanding": "问名字"})
        chat = LocalChat(rt, g, None, None)
        u = chat.understand("你对这个名字满意吗？")
        check("R51 解析链保留 discourse/focus",
              u["discourse"] == "question" and u["focus"] == "名字满意",
              f"{u['discourse']}/{u['focus']}")
        g2 = SeqGen({"intent": "chat", "discourse": "question",
                     "focus": "名字满意", "need": "none"})
        chat2 = LocalChat(rt, g2, None, None)
        chat2.say("你对这个名字满意吗？")
        p = g2.inputs[-1]
        check("R52 立场进入表达上下文", "本轮方式：hold_name" in p and "暂时没想改" in p,
              p[:60])
        g3 = SeqGen({"intent": "chat", "discourse": ["bad"],
                     "focus": {"x": 1}, "need": 7})
        chat3 = LocalChat(rt, g3, None, None)
        u3 = chat3.understand("随便说说")
        check("R53 错类型不崩溃且取默认",
              u3["valid"] and u3["focus"] == "随便说说" and u3["need"] == "none",
              f"{u3['focus']}/{u3['need']}")
        g4 = SeqGen({"intent": "chat", "discourse": "question", "understanding": "问名字"})
        chat4 = LocalChat(rt, g4, None, None)
        u4 = chat4.understand("你对这个名字满意吗？")
        check("R56 focus 缺失时用理解摘要兜底", u4["focus"] == "问名字", u4["focus"])
        j5 = talk_judge.judge(rt.store, None,
                              {"discourse": "question", "focus": "为什么这么觉得？",
                               "need": "none"},
                              affect={"valence": 0, "arousal": .1, "control": .6,
                                      "uncertainty": .3, "relation": .5},
                              interests=[], boundaries=[], running=[],
                              recent=[{"role": "assistant", "text": "这个名字我暂时没想改。"}])
        check("R57 追问沿用上一话题", j5["stance"] == "hold_name", j5["stance"])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_participation_varies():
    d, rt = fresh()
    try:
        from karen import talk_judge
        aff = {"valence": 0.0, "arousal": 0.1, "control": 0.6,
               "uncertainty": 0.3, "relation": 0.5}
        base = {"discourse": "chat", "focus": "陪聊", "need": "chat"}
        j1 = talk_judge.judge(rt.store, None, base, affect=aff, interests=[],
                              boundaries=[], running=[], commitments=[])
        j2 = talk_judge.judge(rt.store, None, base, affect=aff, interests=[],
                              boundaries=[], running=[{"title": "检索页"}],
                              commitments=[])
        j3 = talk_judge.judge(rt.store, None, base, affect=aff, interests=[],
                              boundaries=[], running=[{"title": "检索页"}],
                              commitments=[{"text": "周五前交索引"}])
        check("R54 真实安排改变参与方式",
              j1["stance"] == "stay_and_chat" and j2["stance"] == "brief_chat"
              and j3["stance"] == "negotiate_time",
              f"{j1['stance']}/{j2['stance']}/{j3['stance']}")
        check("R55 承诺进入立场文本", "周五前交索引" in j3["position"], j3["position"][:40])
        j6 = talk_judge.judge(rt.store, None,
                              {"discourse": "question", "focus": "回到名字，你刚才说你满意吗？",
                               "need": "none"},
                              affect=aff, interests=[{"object": "索引"}],
                              boundaries=[], running=[],
                              recent=[{"role": "karen", "text": "我最近想继续整理索引。"}])
        check("R58 显式回到名字不被上一话题覆盖", j6["stance"] == "hold_name", j6["stance"])
        check("R59 承诺归属不被推给用户", "不会催你" in j3["position"], j3["position"][:40])
        j7 = talk_judge.judge(rt.store, None,
                              {"discourse": "question", "focus": "近况", "need": "chat"},
                              affect=aff, interests=[{"object": "索引"}],
                              boundaries=[], running=[{"title": "检索页"}],
                              commitments=[{"text": "周五交付"}], text="你最近有想做的事吗？")
        check("R60 自主提问优先于陪聊", j7["stance"] == "continue_project", j7["stance"])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    t_state(); t_feedback(); t_planner(); t_index_excludes_artifacts()
    t_feedback_preserves_state(); t_mixed_intent(); t_negation_and_dates()
    t_scope_and_dedupe(); t_choose_kernel()
    t_search_page(); t_fingerprint_content(); t_revise_same_project()
    t_simple_chat_executes(); t_artifact_isolation(); t_receipt_not_overturned()
    t_affect_changes_choice(); t_context_minimal(); t_hypo_and_desire(); t_discourse_side_effects(); t_talk_judge(); t_understand_end_to_end(); t_participation_varies()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    sys.exit(0 if FAIL == 0 else 1)
