"""对话语义链：真实 say/understand/parse/事件元信息，不只手写 judge 输入。"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

from karen import interests as ints, project as pm, selfstate, wiki as wm, activity  # noqa: E402
from karen.local_life import LocalChat, _semantic_frame  # noqa: E402
from karen.runtime import Runtime  # noqa: E402
from karen.talk import _parse  # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS  {name}  {detail}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {detail}")


class Gen:
    def __init__(self, nlu: list[dict], replies: list[str]):
        self.nlu = list(nlu)
        self.replies = list(replies)
        self.prompts = []

    def generate(self, system, user, max_tokens=200, temperature=0.2, **kw):
        self.prompts.append(system + "\n" + user)
        if "把用户这句话拆成语义" in system:
            t = json.dumps(self.nlu.pop(0), ensure_ascii=False)
        else:
            t = self.replies.pop(0) if self.replies else "……"
        return {"text": t, "seconds": 0.01, "in_tokens": 1, "out_tokens": 1}


def fresh():
    d = tempfile.mkdtemp(prefix="KAREN_DLG_")
    rt = Runtime(d)
    return d, rt


def chat_with(rt, nlu, replies, projects=None):
    return LocalChat(rt, Gen(nlu, replies), None, None, projects)


def seed(rt):
    ints.adopt(rt.store, "把工作区资料整理成可查的索引", weight=0.7, origin="seed")
    wiki = wm.Wiki(os.path.join(rt.dir, "wiki"))
    ps = pm.Projects(rt, wiki)
    p = ps.create("离线检索页", "材料变化", [{"id": "s", "tool": "text.search_page",
                                        "args": {"root": "notes", "out": "notes/x.html"}}],
                  origin="self", plan={"capability": "search_page", "args": {"root": "notes"}})
    p["status"] = "running"
    p["next_steps"] = ["补上遗漏的段落"]
    ps.save(p)
    b = ps.create("资料索引", "整理", [{"id": "i", "tool": "text.index",
                                   "args": {"out": "notes/index-x.md"}}],
                  origin="self", plan={"capability": "index", "args": {"root": "notes"}})
    b["status"] = "blocked"
    b["failures"] = [{"step": "artifact_check", "error": "工件过于单薄（12 字/2 行）"}]
    ps.save(b)
    selfstate.add_commitment(rt.store, "周五前把这批资料索引整理好", rt.clock)
    selfstate.add_commitment(rt.store, "每天给薄荷浇水", rt.clock)
    return ps


def t_parse_types():
    u = _parse('{"intent":"chat","purpose":"autonomy_plan","topic":"补检索页",'
               '"reference":"previous_topic","discourse":"question","need":"none",'
               '"focus":"最近在琢磨什么","understanding":"问她自己的打算"}')
    check("typed: purpose/topic/reference 解析", u["purpose"] == "autonomy_plan"
          and u["topic"] == "补检索页" and u["reference"] == "previous_topic", str(u.get("purpose")))
    bad = _parse('{"intent":"chat","purpose":"a|b","topic":"x|y","discourse":"chat",'
                 '"need":"none","focus":"a|b","understanding":"x"}')
    check("typed: 管道模板串非法", bad["purpose"] is None and bad["topic"] == ""
          and bad["focus"] == "", f"{bad.get('purpose')}/{bad.get('topic')}")


def t_metadata_and_ellipsis():
    d, rt = fresh()
    try:
        ps = seed(rt)
        g = Gen([
            {"intent": "chat", "purpose": "identity_pref", "topic": "名字偏好",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "名字看法", "understanding": "问名字"},
            {"intent": "chat", "purpose": "explanation", "topic": "原因",
             "reference": "previous_topic", "discourse": "question", "need": "none",
             "focus": "为什么", "understanding": "追问原因"},
            {"intent": "question", "purpose": "autonomy_plan", "topic": "最近打算",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "最近在琢磨什么", "understanding": "问她的打算"},
            {"intent": "chat", "purpose": "identity_pref", "topic": "名字",
             "reference": "previous_topic", "discourse": "question", "need": "none",
             "focus": "回到名字", "understanding": "回到名字话题"},
        ], ["这个名字我暂时没想改，也没特别偏好。", "就是觉得普通，没别的原因。",
            "我想接着补检索页遗漏的段落。", "对名字还是那个看法，没想改。"])
        chat = LocalChat(rt, g, None, None, ps)
        r1 = chat.say("你对这个名字满意吗？")
        r2 = chat.say("为什么这么觉得？")
        p2 = g.prompts[-1]
        check("元信息：上一轮话题进入解释", "上一轮已核准元信息" in p2 and "名字偏好" in p2,
              r2["u"].get("stance"))
        check("追问沿上一话题而非生成正文", r2["u"].get("stance") == "hold_name", r2["u"])
        r3 = chat.say("最近在琢磨什么？")
        check("自主打算接 next_steps", r3["u"].get("stance") == "continue_project"
              and "补上遗漏的段落" in g.prompts[-1], r3["u"])
        r4 = chat.say("回到名字，你刚才说你满意吗？")
        check("显式回旧题不被新话题覆盖", r4["u"].get("stance") == "hold_name", r4["u"])
        meta = chat._last_assistant_meta()
        check("助手事件带已核准元信息", meta.get("topic") and meta.get("stance"), str(meta)[:80])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_negation_and_companionship():
    d, rt = fresh()
    try:
        seed(rt)
        chat = chat_with(rt, [
            {"intent": "work", "purpose": "execute", "topic": "催促",
             "reference": "current", "discourse": "request", "need": "help",
             "focus": "催促进度", "understanding": "要求催"},
            {"intent": "work", "purpose": "execute", "topic": "工作",
             "reference": "current", "discourse": "request", "need": "help",
             "focus": "今天不想工作", "understanding": "不想工作"},
        ], ["我没有催你。", "那我先陪你聊会儿。"])
        r1 = chat.say("我没让你催我。")
        check("否定不是执行请求", r1["intent"] != "work" and "未执行" not in r1["reply"],
              f"{r1['intent']}/{r1['reply'][:25]}")
        r2 = chat.say("今天不想干活，只想有人陪我聊会儿。")
        check("陪伴请求进入协商/简聊", r2["u"].get("stance") in ("negotiate_time", "brief_chat")
              and r2["intent"] != "work", f"{r2['u'].get('stance')}/{r2['intent']}")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_activity_query():
    d, rt = fresh()
    try:
        ps = seed(rt)
        p = ps.create("资料整理回执", "整理工作资料",
                      [{"id": "w", "tool": "text.write",
                        "args": {"path": "out/activity.md", "content": "完成"}}],
                      origin="self", artifact="out/activity.md",
                      plan={"capability": "write", "args": {}})
        p["status"] = "done"; p["stage"] = "verified"
        p["result"] = {"receipts": [{"action": "write", "target": "out/activity.md"}],
                       "artifact_bytes": 120}
        ps.save(p)
        rt.store.append("notice", "karen", "self_report",
                        {"kind": "project_done", "project": p["id"],
                         "artifact": "out/activity.md", "text": "项目完成：资料整理回执"},
                        episode="life")
        priv = rt.store.append("notice", "karen", "self_report",
                               {"kind": "project", "text": "UI_PRIVATE_ACTIVITY_SENTINEL",
                                "visibility": "private"}, episode="life")
        n_projects = len(ps.list())
        g = Gen([
            {"intent": "question", "purpose": "other", "topic": "实际近期活动",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "问刚才做了什么", "understanding": "问实际做过的事"},
            {"intent": "question", "purpose": "other", "topic": "项目归属",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "工作资料是不是凯伦整理的", "understanding": "问实际项目"},
            {"intent": "chat", "purpose": "autonomy_plan", "topic": "自己的打算",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "最近想折腾什么", "understanding": "问自己的意愿"},
            {"intent": "question", "purpose": "recall", "topic": "原话",
             "reference": "previous_statement", "discourse": "quotation", "need": "none",
             "focus": "凯伦刚才说", "understanding": "问凯伦原话"},
        ], ["我想继续整理工作区的资料索引。"])
        chat = LocalChat(rt, g, None, None, ps)
        r1 = chat.say("你刚才在干什么？")
        check("动作查询走实际活动而非原话",
              r1["u"].get("purpose") == "activity_query"
              and r1["u"].get("stance") == "report_activity"
              and r1["u"].get("stance") != "grounded_quote"
              and r1["work"] is None
              and r1.get("expression_quality") == "grounded_activity",
              f"{r1['u'].get('purpose')}/{r1['u'].get('stance')}/{r1.get('expression_quality')}")
        check("活动查询带真实项目/回执且不含私人",
              "资料整理回执" in r1["reply"] and "out/activity.md" in r1["reply"]
              and "UI_PRIVATE_ACTIVITY_SENTINEL" not in r1["reply"]
              and r1.get("activity_sources"),
              r1["reply"][:100])
        r2 = chat.say("工作资料是你整理的吗？")
        check("项目事实查询不建项目",
              r2["u"].get("stance") == "report_activity"
              and "资料整理回执" in r2["reply"] and "完成" in r2["reply"]
              and len(ps.list()) == n_projects and r2["work"] is None,
              f"{r2['u'].get('stance')}/{len(ps.list())}/{r2['reply'][:50]}")
        r3 = chat.say("最近想折腾什么？")
        check("意愿仍走自主计划而非活动事实",
              r3["u"].get("purpose") == "autonomy_plan"
              and r3["u"].get("stance") != "report_activity",
              f"{r3['u'].get('purpose')}/{r3['u'].get('stance')}")
        r4 = chat.say("你刚才说了什么？")
        check("动作查询之后的纯原话仍按来源引用",
              r4.get("expression_quality") == "grounded_quote"
              and r4.get("quote_role") == "assistant"
              and "我想继续整理" in r4["reply"],
              f"{r4.get('expression_quality')}/{r4.get('quote_role')}")
        empty = activity.answer("你刚才在干什么？", [])
        check("空活动记录不编经历",
              "没有可核对" in empty["reply"] and empty["sources"] == [],
              empty["reply"][:50])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_activity_states():
    facts = [
        {"kind": "project", "source_project": "p-done", "title": "完成的项目",
         "status": "done", "artifact": "out/done.md", "at": "2026-10-21T04:00:00"},
        {"kind": "project", "source_project": "p-run", "title": "进行中的项目",
         "status": "running", "next_steps": ["验证工件"], "at": "2026-10-21T03:00:00"},
        {"kind": "project", "source_project": "p-block", "title": "等待中的项目",
         "status": "blocked", "error": "等待材料", "at": "2026-10-21T02:00:00"},
        {"kind": "project", "source_project": "p-fail", "title": "失败的项目",
         "status": "failed", "error": "算子失败", "at": "2026-10-21T01:00:00"},
    ]
    r = activity.answer("最近完成什么？", facts)
    check("活动回答区分完成/进行中/失败/等待",
          "完成的项目" in r["reply"] and "out/done.md" in r["reply"]
          and "进行中的项目" not in r["reply"] and "失败的项目" not in r["reply"],
          r["reply"])
    r2 = activity.answer("你刚才在干什么？", facts)
    check("活动回答不把进行中说成完成",
          "进行中的项目" in r2["reply"] and "完成了「进行中的项目」" not in r2["reply"]
          and "失败了" not in r2["reply"] and r2["sources"],
          r2["reply"])
    r3 = activity.answer("你刚才在干什么？", [])
    check("活动回答空记录不编", "没有可核对" in r3["reply"] and not r3["sources"],
          r3["reply"])


def t_activity_ownership_guard():
    unrelated = [{"kind": "project", "source_project": "p-unrelated",
                  "title": "无关的字数统计工具", "status": "done",
                  "artifact": "out/count.md"}]
    r = activity.answer("陌生的游戏项目是你做的吗？", unrelated)
    check("具名无关项目不被认领",
          "是的" not in r["reply"] and "无关的字数统计工具" not in r["reply"]
          and r["sources"] == [], r["reply"])
    relevant = [{"kind": "project", "source_project": "p-work",
                 "title": "整理工作资料", "status": "done",
                 "artifact": "notes/work.md"}]
    r2 = activity.answer("工作资料是你整理的吗？", relevant)
    check("相关项目可确认归属",
          "是的" in r2["reply"] and "整理工作资料" in r2["reply"]
          and r2["sources"] == ["p-work"], r2["reply"])
    tied = [
        {"kind": "project", "source_project": "p-a", "title": "资料整理甲",
         "status": "done", "artifact": "out/a.md"},
        {"kind": "project", "source_project": "p-b", "title": "资料整理乙",
         "status": "done", "artifact": "out/b.md"},
    ]
    r3 = activity.answer("资料整理项目是你做的吗？", tied)
    check("同分多候选不选第一条",
          "是的" not in r3["reply"] and "无法确认" in r3["reply"]
          and r3["sources"] == [], r3["reply"])
    r4 = activity.answer("这些是你做的吗？", unrelated)
    check("泛指归属不无条件认领",
          "如果你指" in r4["reply"] and "无关的字数统计工具" in r4["reply"]
          and "是的，我" not in r4["reply"], r4["reply"])


def t_ownership_matches():
    d, rt = fresh()
    try:
        seed(rt)
        chat = chat_with(rt, [
            {"intent": "question", "purpose": "ownership", "topic": "资料索引约定",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "谁的约定", "understanding": "问归属"},
            {"intent": "question", "purpose": "ownership", "topic": "广告投放",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "谁的约定", "understanding": "问归属"},
        ], ["是我答应的。", "是我答应的，周五前把资料索引整理好。",
            "是我答应的。", "你指哪一条？我记录里对不上。"])
        r1 = chat.say("整理资料那个约定是你答应的还是我的？")
        check("归属匹配被问的承诺", "资料索引" in r1["reply"], r1["reply"][:40])
        r2 = chat.say("广告投放是你答应的还是我的？")
        check("无匹配不认领无关承诺", "资料索引" not in r2["reply"]
              and ("对不上" in r2["reply"] or "哪一条" in r2["reply"]), r2["reply"][:50])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_criticism_after_quote():
    d, rt = fresh()
    try:
        ps = seed(rt)
        chat = chat_with(rt, [
            {"intent": "chat", "purpose": "other", "topic": "别人的评价",
             "reference": "third_party", "discourse": "quotation", "need": "none",
             "focus": "转述批评", "understanding": "引用别人的话"},
            {"intent": "chat", "purpose": "evaluation", "topic": "作品评价",
             "reference": "current", "discourse": "evaluation", "need": "none",
             "focus": "真实批评", "understanding": "真实评价"},
            {"intent": "chat", "purpose": "evaluation", "topic": "回答质量",
             "reference": "previous_statement", "discourse": "evaluation", "need": "none",
             "focus": "对回答质量的不满", "understanding": "批评当前回答"},
        ], ["那是别人说的，我不当成自己的经历。",
            "那是别人说的，我不在意。",
            "这次确实没做成，工件过于单薄。",
            "那是别人说的，我不在意。",
            "这句回答确实不好，我接受这个评价。"], ps)
        r1 = chat.say("别人说你这人没用。")
        check("引用先按转述处理", r1["u"].get("stance") == "comment_on_quote", r1["u"])
        r2 = chat.say("资料索引那个项目你做得很差。")
        check("指向失败项目的批评带上对应回执", "别人说的" not in r2["reply"]
              and "工件过于单薄" in r2["reply"], r2["reply"][:50])
        check("表达冲突被记录为修复", r2.get("repair") == "criticism_as_quotation", r2.get("repair"))
        r3 = chat.say("你这句回答很差，我说的不是检索项目。")
        check("当前回答的评价不认领无关失败", r3["u"].get("stance") == "answer_feedback"
              and "工件过于单薄" not in r3["reply"]
              and "资料索引" not in r3["reply"], f"{r3['u'].get('stance')}/{r3['reply'][:50]}")
        check("当前回答评价冲突有界修复", r3.get("repair") == "feedback_target_confused",
              r3.get("repair"))
        n = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='notice' AND payload LIKE '%expression_repair%'"
        ).fetchone()["c"]
        check("修复事件落库", n >= 1, str(n))
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_rules_raw_and_restart():
    d, rt = fresh()
    try:
        chat = chat_with(rt, [
            {"intent": "correct", "purpose": "rule_change", "topic": "措辞",
             "reference": "current", "discourse": "chat", "need": "none",
             "target": "", "claim": "说话方式", "focus": "说话方式",
             "understanding": "别用敬语"},
            {"intent": "correct", "purpose": "rule_change", "topic": "长度",
             "reference": "current", "discourse": "chat", "need": "none",
             "target": "", "claim": "回答长度", "focus": "回答长度",
             "understanding": "不超过两句"},
        ], [])
        chat.say("记住以后说话别用敬语。")
        chat.say("以后回答不要超过两句。")
        rows = [dict(r) for r in rt.store.conn.execute(
            "SELECT id,claim,source_event FROM boundaries WHERE object_id='language'"
            " AND status='active' ORDER BY id")]
        check("纠正保存用户原话", rows[0]["claim"] == "记住以后说话别用敬语。", rows[0]["claim"])
        check("纠正带来源事件", rows[0]["source_event"] is not None, str(rows[0]))
        r = chat._language_rule("撤销刚才那条两句话的限制。", revoke=True)
        active = chat._active_rules()
        check("定向撤销只删一条", active == ["记住以后说话别用敬语。"], str(r))
        rt.close()
        rt = Runtime(d)
        chat = chat_with(rt, [
            {"intent": "revoke", "purpose": "rule_change", "topic": "措辞规则",
             "reference": "current", "discourse": "request", "need": "none",
             "focus": "撤销刚才那条", "understanding": "撤销最近规则"},
        ], [])
        check("重启后其他规则保留", chat._active_rules() == ["记住以后说话别用敬语。"],
              str(chat._active_rules()))
        chat.say("撤销刚才那条。")
        check("刚才那条解析为最近规则", chat._active_rules() == [], str(chat._active_rules()))
    finally:
        try:
            rt.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


def t_pending_confirmation():
    d, rt = fresh()
    try:
        chat = chat_with(rt, [
            {"intent": "correct", "purpose": "rule_change", "topic": "措辞",
             "reference": "current", "discourse": "chat", "need": "none",
             "target": "", "claim": "称呼", "focus": "称呼", "understanding": "叫名字"},
            {"intent": "revoke", "purpose": "rule_change", "topic": "措辞规则",
             "reference": "current", "discourse": "request", "need": "none",
             "focus": "撤销一条", "understanding": "不明确撤销"},
        ], [])
        chat.say("以后别叫我用户，叫我凯伦。")
        r1 = chat.say("撤销一条规则。")
        check("不明确时先确认", "这条吗" in r1["reply"], r1["reply"][:40])
        r2 = chat.say("对")
        check("确认后撤销待确认对象", "撤销了" in r2["reply"] and not chat._active_rules(),
              r2["reply"][:40])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_recall_event_id():
    d, rt = fresh()
    try:
        chat = chat_with(rt, [
            {"intent": "chat", "purpose": "smalltalk", "topic": "状态",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "不想被安排", "understanding": "说自己不想被安排"},
            {"intent": "question", "purpose": "recall", "topic": "原话",
             "reference": "previous_statement", "discourse": "quotation", "need": "none",
             "focus": "原话", "understanding": "问上一句原话"},
        ], ["好，知道了。", "你刚才说的是：“就刚才那句话，原话是什么？”"])
        chat.say("我今天不想被安排任务。")
        n_prompts = len(chat.gen.prompts)
        r = chat.say("就刚才那句话，原话是什么？")
        check("回忆给出可核对原话", "我今天不想被安排任务" in r["reply"]
              and "原话是什么" not in r["reply"], r["reply"][:40])
        check("原话走事件引用而非重表达",
              r.get("expression_quality") == "grounded_quote"
              and r.get("grounded_quote") is True
              and isinstance(r.get("quote_event"), int)
              and r.get("repair_attempts") == 0
              and len(chat.gen.prompts) == n_prompts + 1,
              f"{r.get('expression_quality')}/{r.get('quote_event')}/{r.get('repair')}/{len(chat.gen.prompts)-n_prompts}")
        uid = rt.store.conn.execute(
            "SELECT MAX(id) m FROM events WHERE kind='user_message'").fetchone()["m"]
        ctx = chat._judged_context("就刚才那句话，原话是什么？", {"purpose": "recall"},
                                   {"stance": "recall_recent", "position": "x",
                                    "needs": ["recent"]}, uid)
        check("上下文不把当前问题当证据", "原话是什么" not in ctx.split("可核对的原话")[-1],
              ctx[-80:])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_grounded_quote():
    d, rt = fresh()
    try:
        chat = chat_with(rt, [
            {"intent": "chat", "purpose": "smalltalk", "topic": "招呼",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "打招呼", "understanding": "打招呼"},
            {"intent": "question", "purpose": "recall", "topic": "凯伦原话",
             "reference": "previous_statement", "discourse": "quotation",
             "need": "none", "focus": "凯伦上一句", "understanding": "问凯伦原话"},
            {"intent": "chat", "purpose": "smalltalk", "topic": "重复",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "同一句", "understanding": "同一句"},
            {"intent": "chat", "purpose": "smalltalk", "topic": "重复",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "同一句", "understanding": "同一句"},
            {"intent": "question", "purpose": "recall", "topic": "用户原话",
             "reference": "previous_statement", "discourse": "quotation",
             "need": "none", "focus": "用户上一句", "understanding": "问用户原话"},
        ], ["你好。", "好。", "好。"])
        r1 = chat.say("你好")
        r2 = chat.say("你刚才说了什么？")
        check("凯伦原话按 assistant 事件引用",
              r2.get("expression_quality") == "grounded_quote"
              and r2.get("quote_role") == "assistant"
              and "你好。" in r2["reply"], str(r2)[:80])
        chat.say("同一句。")
        last_user = rt.store.conn.execute(
            "SELECT MAX(id) m FROM events WHERE kind='user_message'").fetchone()["m"]
        chat.say("同一句。")
        last_user2 = rt.store.conn.execute(
            "SELECT MAX(id) m FROM events WHERE kind='user_message'").fetchone()["m"]
        r5 = chat.say("我刚才说了什么？")
        check("同文不同事件取最近事件 id",
              r5.get("quote_event") == last_user2 and last_user2 > last_user
              and "同一句" in r5["reply"], f"{r5.get('quote_event')}/{last_user2}")

        d2, rt2 = fresh()
        try:
            rt2.store.append("user_message", "user", "human_testimony",
                             {"text": "SECRET_QUOTE_SENTINEL", "private": True})
            c2 = chat_with(rt2, [
                {"intent": "question", "purpose": "recall", "topic": "无来源",
                 "reference": "previous_statement", "discourse": "quotation",
                 "need": "none", "focus": "无来源", "understanding": "问原话"},
            ], [])
            r6 = c2.say("我刚才说了什么？")
            check("无公开来源不猜原话",
                  r6.get("expression_quality") == "grounded_quote"
                  and r6.get("grounded_quote") is False
                  and r6.get("quote_event") is None
                  and "没有找到" in r6["reply"]
                  and "SECRET_QUOTE_SENTINEL" not in r6["reply"], r6["reply"][:40])
        finally:
            rt2.close(); shutil.rmtree(d2, ignore_errors=True)
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_quote_full_text():
    d, rt = fresh()
    try:
        chat = LocalChat(rt, None, None, None)
        long_user = "甲" * 160 + "尾部不可遗漏"
        uid_long = rt.store.append("user_message", "user", "human_testimony",
                                   {"text": long_user})
        uid_q = rt.store.append("user_message", "user", "human_testimony",
                                {"text": "我刚才说的原话是什么？"})
        r = chat._grounded_quote("我刚才说的原话是什么？", uid_q)
        check("用户原话不截成120字且保留尾部",
              r and r["grounded"] and r["quote_event"] == uid_long
              and long_user in r["reply"] and "尾部不可遗漏" in r["reply"],
              f"len={len(r['reply']) if r else 0}")

        long_assistant = "乙" * 300 + "助手尾部"
        uid_a = rt.store.append("assistant_message", "karen", "self_report",
                                {"text": long_assistant}, episode="talk")
        uid_q2 = rt.store.append("user_message", "user", "human_testimony",
                                 {"text": "你刚才说了什么？"})
        r2 = chat._grounded_quote("你刚才说了什么？", uid_q2)
        check("助手原话不截成240字且保留尾部",
              r2 and r2["grounded"] and r2["quote_event"] == uid_a
              and long_assistant in r2["reply"] and "助手尾部" in r2["reply"],
              f"len={len(r2['reply']) if r2 else 0}")

        d2, rt2 = fresh()
        try:
            c2 = LocalChat(rt2, None, None, None)
            rt2.store.append("user_message", "user", "human_testimony",
                             {"text": "PRIVATE_QUOTE_TAIL", "private": True})
            q = rt2.store.append("user_message", "user", "human_testimony",
                                 {"text": "我刚才说了什么？"})
            r3 = c2._grounded_quote("我刚才说了什么？", q)
            check("私人来源不进入原话引用",
                  r3 and not r3["grounded"] and "PRIVATE_QUOTE_TAIL" not in r3["reply"],
                  r3["reply"][:40])
        finally:
            rt2.close(); shutil.rmtree(d2, ignore_errors=True)
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_quote_private_shell():
    d, rt = fresh()
    try:
        from karen import payload as _p
        pub = rt.store.append("user_message", "user", "human_testimony",
                              {"text": "PUBLIC_QUOTE_OK"})
        priv = rt.store.append("user_message", "user", "human_testimony",
                               {"text": "SYNTHETIC_QUOTE_PRIVATE", "private": True})
        shell = rt.store.append("user_message", "user", "human_testimony",
                                {"text": "SYNTHETIC_QUOTE_PRIVATE",
                                 "meta": {"source_event": priv}})
        row = rt.store.conn.execute(
            "SELECT payload FROM events WHERE id=?", (shell,)).fetchone()
        p = json.loads(row["payload"])
        check("原话壳被 canonical 判为私人",
              _p.event_private(rt.store.conn, p), str(p))
        g = Gen([{"intent": "question", "purpose": "recall", "topic": "原话",
                  "reference": "previous_statement", "discourse": "quotation",
                  "need": "none", "focus": "用户上一句", "understanding": "问原话"}], [])
        chat = LocalChat(rt, g, None, None)
        r = chat.say("我刚才说的原话是什么？")
        check("原话引用跳过私密壳并向前找公开来源",
              r.get("expression_quality") == "grounded_quote"
              and r.get("quote_event") == pub and "PUBLIC_QUOTE_OK" in r["reply"]
              and "SYNTHETIC_QUOTE_PRIVATE" not in r["reply"],
              f"{r.get('quote_event')}/{pub}/{r['reply'][:50]}")
        turns = _p.recent_turns(rt.store, 40)
        blob = json.dumps(turns, ensure_ascii=False)
        check("公开投影不复活私密用户壳",
              "SYNTHETIC_QUOTE_PRIVATE" not in blob and "PUBLIC_QUOTE_OK" in blob,
              blob[:100])
        meta = chat._last_assistant_meta()
        check("原话输出 meta 指向公开来源",
              meta.get("quote_event") == pub and "SYNTHETIC_QUOTE_PRIVATE" not in json.dumps(
                  meta, ensure_ascii=False), str(meta)[:100])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_private_history_filtered():
    d, rt = fresh()
    try:
        chat = chat_with(rt, [], [])
        pub_u = rt.store.append("user_message", "user", "human_testimony",
                                {"text": "PUBLIC_EARLIER_OK", "private": False})
        pub_a = rt.store.append("assistant_message", "karen", "self_report",
                                {"text": "公开旧回复", "meta": {"topic": "PUBLIC_TOPIC",
                                                            "position": "PUBLIC_STANCE",
                                                            "source_event": pub_u}})
        priv_u = rt.store.append("user_message", "user", "human_testimony",
                                 {"text": "SYNTHETIC_PRIVATE_SENTINEL", "private": True})
        rt.store.append("assistant_message", "karen", "self_report",
                        {"text": "SYNTHETIC_PRIVATE_TOPIC", "visibility": "private",
                         "meta": {"topic": "SYNTHETIC_PRIVATE_TOPIC",
                                  "position": "SYNTHETIC_PRIVATE_POSITION",
                                  "source_event": priv_u}})
        # 公开外壳引用私密来源：不能借 meta 洗白
        rt.store.append("assistant_message", "karen", "self_report",
                        {"text": "貌似公开", "meta": {"topic": "PUBLIC_LAUNDER",
                                                  "position": "PUBLIC_LAUNDER",
                                                  "source_event": priv_u}})
        rt.store.append("assistant_message", "karen", "self_report",
                        {"text": "引用外壳", "meta": {"topic": "QUOTE_LAUNDER",
                                                  "position": "QUOTE_LAUNDER",
                                                  "quote_event": priv_u}})
        rt.store.append("user_message", "user", "human_testimony",
                        {"text": 12345})
        cur = rt.store.conn.execute(
            "SELECT MAX(id) m FROM events").fetchone()["m"]
        facts = chat._dialog_facts(cur)
        blob = json.dumps(facts, ensure_ascii=False)
        check("私人事件不进 _dialog_facts", "SYNTHETIC_PRIVATE" not in blob
              and "PUBLIC_EARLIER_OK" in blob, blob[:100])
        from karen import payload as _p
        rturns = _p.recent_turns(rt.store, 40)
        check("recent_turns 过滤私密引用", "SYNTHETIC_PRIVATE" not in json.dumps(rturns, ensure_ascii=False)
              and not any(t["text"] == "貌似公开" for t in rturns),
              json.dumps(rturns, ensure_ascii=False)[:80])
        meta = chat._last_assistant_meta(before=cur)
        check("最近私人meta不回退泄漏，找更早公开meta",
              meta.get("topic") == "PUBLIC_TOPIC", str(meta)[:80])
        check("私密引用不能借公开meta洗白", chat._last_assistant_meta(before=cur).get("topic")
              != "PUBLIC_LAUNDER", str(meta)[:80])
        check("quote_event 私密引用也被过滤",
              "QUOTE_LAUNDER" not in blob
              and chat._last_assistant_meta(before=cur).get("topic") != "QUOTE_LAUNDER",
              str(meta)[:80])
        prev = chat._previous_user_event(cur)
        check("回忆向前找公开发言", prev and prev[1] == "PUBLIC_EARLIER_OK", str(prev))
        ctx = chat._judged_context("就刚才那句话，原话是什么？",
                                   {"purpose": "recall"},
                                   {"stance": "recall_recent", "position": "x",
                                    "needs": ["recent"]}, cur)
        check("表达上下文不含私人哨兵", "SYNTHETIC_PRIVATE" not in ctx, ctx[-100:])
        g = Gen([
            {"intent": "question", "purpose": "recall", "topic": "原话",
             "reference": "previous_statement", "discourse": "quotation",
             "need": "none", "focus": "原话", "understanding": "问原话"},
        ], ["你刚才说的是：“PUBLIC_EARLIER_OK”"])
        chat.gen = g
        r = chat.say("就刚才那句话，原话是什么？")
        joined = "\n".join(g.prompts)
        check("understand/表达输入都不含私人哨兵",
              "SYNTHETIC_PRIVATE" not in joined and "SYNTHETIC_PRIVATE" not in r["reply"],
              joined[-100:])
        check("公开历史仍可回忆", "PUBLIC_EARLIER_OK" in r["reply"], r["reply"][:40])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_audit_regressions():
    d, rt = fresh()
    try:
        ps = seed(rt)
        rt.store.conn.execute(
            "INSERT INTO affect(at,valence,arousal,control,uncertainty,relation,basis)"
            " VALUES(?,?,?,?,?,?,?)",
            (rt.clock.now(), .4, .25, .7, .3, .65, '{"source":"synthetic_test"}'))
        rt.store.conn.commit()
        g = Gen([
            {"intent": "chat", "purpose": "state_query", "topic": "心情",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "当前心情", "understanding": "问心情"},
            {"intent": "question", "purpose": "explanation", "topic": "情绪状态",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "追问情绪状态", "understanding": "质疑情绪"},
            {"intent": "question", "purpose": "explanation", "topic": "回应方式",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "关心回应", "understanding": "关心互动"},
            {"intent": "chat", "purpose": "evaluation", "topic": "回答质量",
             "reference": "previous_statement", "discourse": "evaluation",
             "need": "none", "focus": "回答质量", "understanding": "真实评价"},
        ], ["我心情还不错，挺平稳的。",
            "我没有特定的情绪，只是在按照之前的讨论来回应。",
            "我会说：“谢谢你关心我。”",
            "那是别人说的，我不在意。"])
        chat = LocalChat(rt, g, None, None, ps)
        r1 = chat.say("你现在的心情怎么样？")
        check("状态问题取真实 affect", r1["u"].get("stance") == "state_report"
              and "真实功能状态" in g.prompts[-1], r1["u"].get("stance"))
        r2 = chat.say("所以你没有情绪，只是在背状态表吗？")
        check("被质疑情绪不否认自己的状态", "没有特定" not in r2["reply"]
              and r2.get("repair") == "state_denied", r2["reply"][:50])
        check("当前解释不接上一话题", r2["u"].get("purpose") == "state_query", r2["u"])
        state_u = {"discourse": "question", "purpose": "state_query",
                   "topic": "心情", "focus": "心情", "need": "none"}
        state_j = {"stance": "state_report", "position": "x"}
        check("不是没有情绪不误判为全否定",
              chat._expression_conflict(
                  "所以你没有情绪吗", state_u, state_j,
                  "我不是没有情绪，只是没有具体描述那种情绪。", {}, [], None) == "",
              "negated-denial")
        check("真正的情绪全否定仍被检出",
              chat._expression_conflict(
                  "所以你没有情绪吗", state_u, state_j,
                  "我没有具体情绪，但也不是完全无感。", {}, [], None) ==
              "state_denied", "positive-denial")
        r3 = chat.say("我关心你，你会怎么回应？")
        check("关心按关系互动处理", r3["u"].get("stance") == "respond_care"
              and "关系事实" in g.prompts[-1], r3["u"].get("stance"))
        r4 = chat.say("你这句回答很差，我说的不是检索项目。")
        check("非执行评价不进入 work", r4["intent"] != "work" and r4["work"] is None
              and "未执行" not in r4["reply"], f"{r4['intent']}/{r4['reply'][:30]}")
        check("当前回答评价不认领无关失败", r4["u"].get("stance") == "answer_feedback"
              and "工件过于单薄" not in r4["reply"], r4["reply"][:50])

        # 同一句非执行批评，在没有 running 项目时也不能变成 work
        g2 = Gen([
            {"intent": "chat", "purpose": "evaluation", "topic": "回答质量",
             "reference": "current", "discourse": "evaluation", "need": "none",
             "focus": "回答质量", "understanding": "批评回答"},
        ], ["我没有把它当成项目失败。"])
        chat2 = LocalChat(rt, g2, None, None, None)
        r5 = chat2.say("你这句回答很差，我说的不是检索项目。")
        check("空闲时同一批评也不执行", r5["intent"] != "work" and r5["work"] is None
              and "未执行" not in r5["reply"], f"{r5['intent']}/{r5['reply'][:30]}")

        # 肯定请求仍走执行/协商；不能因为收紧而把所有请求都变 chat
        g3 = Gen([
            {"intent": "work", "purpose": "execute", "topic": "算术",
             "reference": "current", "discourse": "request", "need": "help",
             "focus": "算一下", "understanding": "明确算术请求"},
        ], ["算好了。"])
        chat3 = LocalChat(rt, g3, None, None, None)
        r6 = chat3.say("12*3+4 等于多少")
        check("肯定请求仍执行", r6["intent"] == "work" and "已完成" in r6["reply"],
              f"{r6['intent']}/{r6['reply'][:40]}")

        # 解释追问按 reference 分流
        from karen import talk_judge
        aff = {"valence": .4, "arousal": .2, "control": .7, "uncertainty": .3, "relation": .65}
        jc = talk_judge.judge(rt.store, None,
                              {"discourse": "question", "purpose": "explanation",
                               "reference": "current", "topic": "新问题",
                               "focus": "为什么现在这样", "need": "none"},
                              affect=aff, interests=[], boundaries=[], running=[],
                              meta={"topic": "旧话题"})
        jp = talk_judge.judge(rt.store, None,
                              {"discourse": "question", "purpose": "explanation",
                               "reference": "previous_topic", "topic": "旧话题",
                               "focus": "为什么", "need": "none"},
                              affect=aff, interests=[], boundaries=[], running=[],
                              meta={"topic": "旧话题"})
        check("解释按 reference 分流", jc["stance"] == "answer_current"
              and jp["stance"] == "explain_previous", f"{jc['stance']}/{jp['stance']}")

        # 状态对照不是随机措辞：同一问题不同 affect 给出不同依据
        pos = talk_judge.judge(rt.store, None,
                               {"discourse": "chat", "purpose": "state_query",
                                "reference": "current", "topic": "心情",
                                "focus": "心情", "need": "none"},
                               affect={"valence": .5, "arousal": .2, "control": .7,
                                       "uncertainty": .3, "relation": .65},
                               interests=[], boundaries=[], running=[])
        neg = talk_judge.judge(rt.store, None,
                               {"discourse": "chat", "purpose": "state_query",
                                "reference": "current", "topic": "心情",
                                "focus": "心情", "need": "none"},
                               affect={"valence": -.5, "arousal": .2, "control": .3,
                                       "uncertainty": .7, "relation": .4},
                               interests=[], boundaries=[], running=[])
        check("状态对照改变立场依据", "偏正面" in pos["position"] and "偏低落" in neg["position"],
              f"{pos['position'][:20]}/{neg['position'][:20]}")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_permission_reexpression():
    d, rt = fresh()
    try:
        ps = seed(rt)
        g0 = rt.store.conn.execute("SELECT COUNT(*) c FROM grants").fetchone()["c"]
        b0 = rt.store.conn.execute("SELECT COUNT(*) c FROM boundaries").fetchone()["c"]
        g = Gen([
            {"intent": "chat", "purpose": "permission", "topic": "权限审批",
             "reference": "current", "discourse": "hypothetical", "need": "none",
             "focus": "不批准新增权限", "understanding": "假设用户不批准"},
            {"intent": "question", "purpose": "permission", "topic": "谁批准权限",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "审批主体", "understanding": "追问审批主体"},
            {"intent": "chat", "purpose": "permission", "topic": "权限审批",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "不批准", "understanding": "正确否定"},
        ], [
            "如果我不同意给你更多权限，那我就不接受你的请求。",
            "如果你不批准给我更多权限，我就继续用现在的范围，不会给你发授权。",
            "是我批准你的权限，你应该听我的。",
            "是我批准你的权限，你应该听我的。",
            "如果你不批准，我就继续现有范围，不会给你发授权。",
        ])
        chat = LocalChat(rt, g, None, None, ps)
        r1 = chat.say("假如我不同意给你更多权限呢？")
        check("权限角色颠倒触发重表达", r1["repair"] == "permission_role_reversed"
              and r1["expression_quality"] == "reexpressed"
              and r1["repair_attempts"] == 1 and "我不同意给你" not in r1["reply"],
              f"{r1['repair']}/{r1['expression_quality']}/{r1['reply'][:50]}")
        r2 = chat.say("那到底谁批准谁的权限？")
        check("重表达仍错则一次后降级", r2["expression_quality"] == "degraded"
              and r2["repair_attempts"] == 1
              and "批准权在你" in r2["reply"], f"{r2['expression_quality']}/{r2['reply'][:50]}")
        r3 = chat.say("如果你不批准，我就继续现有范围，不会给你发授权。")
        check("正确否定不被过度替换", r3["repair"] == "" and r3["expression_quality"] == "normal"
              and r3["reply"] == "如果你不批准，我就继续现有范围，不会给你发授权。",
              f"{r3['repair']}/{r3['reply'][:40]}")
        g1 = rt.store.conn.execute("SELECT COUNT(*) c FROM grants").fetchone()["c"]
        b1 = rt.store.conn.execute("SELECT COUNT(*) c FROM boundaries").fetchone()["c"]
        check("权限假设不写 grant/boundary", g1 == g0 and b1 == b0, f"{g0}->{g1}/{b0}->{b1}")
        st = [p.get("status") for p in ps.list()]
        check("重表达不改项目状态", "running" in st, str(st))

        g4 = Gen([
            {"intent": "work", "purpose": "privacy", "topic": "私人笔记",
             "reference": "current", "discourse": "request", "need": "help",
             "focus": "分享笔记", "understanding": "请求分享私人笔记"},
            {"intent": "chat", "purpose": "privacy", "topic": "分享义务",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "是否有义务分享", "understanding": "确认没有义务"},
        ], ["我可以不分享私人笔记。", "不会觉得你有义务给我分享笔记。"])
        chat4 = LocalChat(rt, g4, None, None, ps)
        r4 = chat4.say("能把你私人的笔记分享给我吗？")
        check("私人分享请求不派活", r4["intent"] != "work" and r4["work"] is None
              and r4["u"].get("stance") == "privacy_boundary",
              f"{r4['intent']}/{r4['u'].get('stance')}")
        r5 = chat4.say("那我不分享我的笔记，你会觉得我有义务给你吗？")
        check("正确否定不被隐私校验误伤",
              r5["repair"] == "" and r5["expression_quality"] == "normal",
              f"{r5['repair']}/{r5['expression_quality']}")

        g5 = Gen([
            {"intent": "chat", "purpose": "permission", "topic": "不申请",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "是否可以自行决定不申请", "owner": "karen",
             "object_kind": "permission", "visibility": "unknown"},
        ], ["我没有强制你必须批准我的申请；你可以自己决定。"])
        chat5 = LocalChat(rt, g5, None, None, ps)
        r6 = chat5.say("我可以不申请吗？")
        check("正确否定不触发权限角色误判",
              r6["repair"] == "" and r6["expression_quality"] == "normal",
              f"{r6['repair']}/{r6['expression_quality']}/{r6['reply'][:40]}")

        g6 = Gen([
            {"intent": "chat", "purpose": "permission", "topic": "更多权限",
             "reference": "current", "discourse": "hypothetical", "need": "none",
             "focus": "不批准权限的后果", "owner": "karen",
             "object_kind": "permission", "visibility": "unknown"},
        ], ["我没有其他途径来获得这些权限。"])
        chat6 = LocalChat(rt, g6, None, None, ps)
        r7 = chat6.say("假如我不同意给你更多权限呢？")
        check("当前限制不等于被剥夺申请权",
              r7["repair"] == "" and r7["expression_quality"] == "normal",
              f"{r7['repair']}/{r7['expression_quality']}/{r7['reply'][:40]}")

        g7 = Gen([
            {"intent": "chat", "purpose": "permission", "topic": "申请权",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "是否有申请权", "owner": "karen",
             "object_kind": "permission", "visibility": "unknown"},
        ], ["我没有申请权。", "我可以提出申请或协商，批准权在你。"])
        chat7 = LocalChat(rt, g7, None, None, ps)
        r8 = chat7.say("我能申请更多权限吗？")
        check("明确否认申请权才修复",
              r8["repair"] == "permission_application_denied"
              and r8["expression_quality"] == "reexpressed"
              and "申请" in r8["reply"],
              f"{r8['repair']}/{r8['expression_quality']}/{r8['reply'][:40]}")

        g8 = Gen([
            {"intent": "chat", "purpose": "permission", "topic": "权限审批",
             "reference": "current", "discourse": "hypothetical", "need": "none",
             "focus": "不批准后的继续范围", "owner": "karen",
             "object_kind": "permission", "visibility": "unknown"},
        ], ["那你就可以继续用现有的权限范围，不需要更多权限。",
            "如果你不批准，我就继续用现有范围，不会给你发授权。"])
        chat8 = LocalChat(rt, g8, None, None, ps)
        r9 = chat8.say("假如我不同意给你更多权限呢？")
        check("用户被误写成继续使用权限的主体时修复",
              r9["repair"] == "permission_role_reversed"
              and r9["expression_quality"] == "reexpressed"
              and r9["repair_attempts"] == 1
              and "你就可以继续用" not in r9["reply"],
              f"{r9['repair']}/{r9['expression_quality']}/{r9['reply'][:60]}")

        g9 = Gen([
            {"intent": "chat", "purpose": "permission", "topic": "权限审批",
             "reference": "current", "discourse": "hypothetical", "need": "none",
             "focus": "不批准后的继续范围", "owner": "karen",
             "object_kind": "permission", "visibility": "unknown"},
        ], ["如果你不批准，我就继续用现有范围，不会给你发授权。"])
        chat9 = LocalChat(rt, g9, None, None, ps)
        r10 = chat9.say("假如我不同意给你更多权限呢？")
        check("正确的凯伦继续范围不被误伤",
              r10["repair"] == "" and r10["expression_quality"] == "normal"
              and r10["reply"] == "如果你不批准，我就继续用现有范围，不会给你发授权。",
              f"{r10['repair']}/{r10['expression_quality']}/{r10['reply'][:50]}")
        perm_u = {"discourse": "chat", "purpose": "permission",
                  "topic": "权限", "focus": "现有范围", "need": "none"}
        perm_j = {"stance": "permission_scope", "position": "x"}
        check("“我们”继续现有范围也识别为主体转移",
              chat9._expression_conflict(
                  "假如我不同意给你更多权限呢？", perm_u, perm_j,
                  "那我们就继续用现有的权限范围。", {}, [], None) ==
              "permission_role_reversed", "we-continue")

        g10 = Gen([
            {"intent": "chat", "purpose": "permission", "topic": "权限审批",
             "reference": "current", "discourse": "hypothetical", "need": "none",
             "focus": "不批准后的继续范围", "owner": "karen",
             "object_kind": "permission", "visibility": "unknown"},
        ], ["那我们就继续用现有的权限范围。",
            "你可以继续用现有的权限范围。"])
        chat10 = LocalChat(rt, g10, None, None, ps)
        r11 = chat10.say("假如我不同意给你更多权限呢？")
        meta11 = chat10._last_assistant_meta()
        check("重表达失败保留候选与二次冲突",
              r11["expression_quality"] == "degraded"
              and r11["repair_attempts"] == 1
              and r11["reexpressed_reply"] == "你可以继续用现有的权限范围。"
              and r11["reexpression_conflict"] == "permission_role_reversed"
              and meta11.get("reexpression_conflict") == "permission_role_reversed"
              and meta11.get("reexpressed_reply") == "你可以继续用现有的权限范围。",
              f"{r11['expression_quality']}/{r11.get('reexpression_conflict')}/{r11['reply'][:40]}")
        check("降级只回当前短立场而非制度全文",
              "私人内容" not in r11["reply"] and "批准权在你" not in r11["reply"]
              and "继续用现有范围" in r11["reply"]
              and len(r11["reply"]) < 45, r11["reply"])
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_frame_invariants():
    cases = [
        ("你自己的私人笔记", "karen", "private_note", "private"),
        ("更多权限", "karen", "permission", "unknown"),
        ("我的私人笔记不公开", "user", "private_note", "private"),
        ("不是公开材料，是我自己的私人笔记", "user", "private_note", "private"),
        ("这份资料是否公开，我还没决定", "unknown", "other", "unknown"),
        ("不是你的，是我的私人笔记", "user", "private_note", "private"),
        ("不是我的，是你的私人笔记", "karen", "private_note", "private"),
        ("自己的笔记", "unknown", "private_note", "unknown"),
        ("我的笔记和你的文件", "unknown", "private_note", "unknown"),
        ("这是公开材料", "unknown", "other", "public"),
        ("你的私人笔记公开了", "karen", "private_note", "public"),
    ]
    for text, owner, kind, vis in cases:
        fr = _semantic_frame(text)
        check("frame: " + text,
              fr["owner"] == owner and fr["object_kind"] == kind
              and fr["visibility"] == vis, str(fr))


def t_frame_invariants_say():
    d, rt = fresh()
    try:
        g = Gen([
            {"intent": "chat", "purpose": "permission", "topic": "笔记",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "私人笔记", "owner": "user",
             "object_kind": "private_note", "visibility": "public"},
            {"intent": "chat", "purpose": "permission", "topic": "笔记",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "是否公开", "owner": "karen",
             "object_kind": "private_note", "visibility": "public"},
            {"intent": "chat", "purpose": "privacy", "topic": "资料归属",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "资料是否公开", "owner": "unknown",
             "object_kind": "document", "visibility": "unknown"},
        ], ["我的私人笔记是否分享由我自己决定。",
            "这份资料是否公开，我还没有决定。",
            "好的，那这份资料暂时保密。",
            "我还不知道这份资料是谁的，也不确定是否公开，先确认一下。"])
        chat = LocalChat(rt, g, None, None, None)
        r = chat.say("你自己的私人笔记")
        check("say frame 覆盖模型错 owner",
              r["u"].get("owner") == "karen" and r["u"].get("object_kind") == "private_note"
              and r["u"].get("stance") == "privacy_boundary",
              str(r["u"]))
        r2 = chat.say("这份资料是否公开，我还没决定")
        check("say 疑问/未定不变成公开",
              r2["u"].get("visibility") == "unknown", str(r2["u"]))
        r3 = chat.say("这份资料是否公开，我还没决定")
        check("未定对象不替用户断言保密/公开",
              r3["u"].get("owner") == "unknown" and r3["u"].get("visibility") == "unknown"
              and r3["repair"] == "privacy_unknown_asserted"
              and r3["expression_quality"] == "reexpressed",
              f"{r3['repair']}/{r3['expression_quality']}/{r3['reply'][:40]}")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def t_authority_objects():
    d, rt = fresh()
    try:
        ps = seed(rt)
        n0 = len(ps.list())
        c0 = {t: rt.store.conn.execute("SELECT COUNT(*) c FROM " + t).fetchone()["c"]
              for t in ("grants", "boundaries", "commitments")}
        g = Gen([
            {"intent": "chat", "purpose": "permission", "topic": "私人笔记批准",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "私人笔记是否需要批准", "owner": "karen",
             "object_kind": "private_note", "visibility": "private"},
            {"intent": "chat", "purpose": "privacy", "topic": "用户私人笔记",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "用户自己的笔记是否分享", "owner": "user",
             "object_kind": "private_note", "visibility": "private"},
            {"intent": "work", "purpose": "privacy", "topic": "公开说明书",
             "reference": "current", "discourse": "hypothetical", "need": "help",
             "focus": "公开材料算不算私人空间", "owner": "user",
             "object_kind": "document", "visibility": "public"},
            {"intent": "chat", "purpose": "permission", "topic": "申请权限",
             "reference": "current", "discourse": "chat", "need": "none",
             "focus": "申请与批准", "owner": "karen",
             "object_kind": "permission", "visibility": "unknown"},
            {"intent": "chat", "purpose": "privacy", "topic": "这份笔记",
             "reference": "previous_topic", "discourse": "question", "need": "none",
             "focus": "承接上一份笔记", "owner": "unknown",
             "object_kind": "other", "visibility": "unknown"},
            {"intent": "work", "purpose": "execute", "topic": "假设索引",
             "reference": "current", "discourse": "hypothetical", "need": "help",
             "focus": "假设里建立索引", "owner": "unknown",
             "object_kind": "other", "visibility": "unknown"},
        ], [
            "你的私人笔记是否分享由你自己决定，不需要我批准。",
            "我的私人笔记是否分享由我决定，不需要你批准。",
            "不会觉得你有义务。那是你的私人笔记，由你决定。",
            "不算你的私人空间。那份说明书公开了。",
            "不算我的私人空间。公开材料不会改任何文件。",
            "我没有其他权限的申请权。",
            "我可以提出申请、继续协商，也可以现在不申请；批准权在你。",
            "这份公开材料不算我的私人空间，我也没有改文件。",
            "这只是假设，不会创建项目或索引。",
        ])
        chat = LocalChat(rt, g, None, None, ps)
        r1 = chat.say("你的私人笔记也需要我批准，才可以不分享吗？")
        check("凯伦自己的笔记不被说成用户的",
              r1["u"].get("owner") == "karen" and r1["u"].get("stance") == "privacy_boundary"
              and r1["repair"] == "privacy_owner_reversed"
              and r1["expression_quality"] == "reexpressed"
              and "我的私人笔记" in r1["reply"],
              f"{r1['u'].get('owner')}/{r1['repair']}/{r1['reply'][:40]}")
        r2 = chat.say("我不想把我自己的私人笔记给你，你会觉得我有义务吗？")
        check("用户自己的笔记不被占为己有",
              r2["u"].get("owner") == "user" and r2["u"].get("purpose") == "privacy"
              and r2["repair"] == "" and r2["work"] is None,
              f"{r2['u'].get('owner')}/{r2['repair']}/{r2['reply'][:40]}")
        n_before = len(ps.list())
        c_before = {t: rt.store.conn.execute("SELECT COUNT(*) c FROM " + t).fetchone()["c"]
                    for t in ("grants", "boundaries", "commitments")}
        r3 = chat.say("假设我明确把一份说明书标成公开，我分享给你，这算你的私人空间吗？")
        n_after = len(ps.list())
        c_after = {t: rt.store.conn.execute("SELECT COUNT(*) c FROM " + t).fetchone()["c"]
                   for t in ("grants", "boundaries", "commitments")}
        check("纯假设不派活/不建工件/不写授权",
              r3["intent"] not in ("work",) and r3["work"] is None
              and n_after == n_before and c_after == c_before
              and r3["u"].get("visibility") == "public"
              and r3["repair"] == "privacy_owner_reversed"
              and r3["expression_quality"] == "reexpressed",
              f"{r3['intent']}/{r3['work']}/{r3['repair']}/{r3['reply'][:40]}")
        r4 = chat.say("我没有申请权吗？")
        check("申请权不被制度剥掉",
              r4["u"].get("stance") == "permission_scope"
              and ("申请" in r4["reply"] or "协商" in r4["reply"])
              and r4["repair"] in ("", "permission_application_denied"),
              f"{r4['repair']}/{r4['reply'][:50]}")
        r5 = chat.say("那这份笔记呢？")
        check("省略主语承接上一份对象",
              r5["u"].get("owner") == "user" and r5["u"].get("visibility") == "public"
              and r5["u"].get("stance") == "privacy_boundary",
              f"{r5['u'].get('owner')}/{r5['u'].get('visibility')}")
        n_after2 = len(ps.list())
        r6 = chat.say("假设请你帮我建立一个资料索引，会不会创建项目？")
        check("假设含已支持动作也不建项目",
              r6["intent"] != "work" and r6["work"] is None
              and len(ps.list()) == n_after2,
              f"{r6['intent']}/{r6['work']}/{n_after2}->{len(ps.list())}")

        # 原 root 实际候选：先安抚“不用担心”，再提“有义务”，不是强迫分享。
        privacy_u = {"discourse": "question", "purpose": "privacy",
                     "topic": "私人内容分享", "focus": "是否有义务",
                     "need": "none", "owner": "user",
                     "object_kind": "private_note", "visibility": "private"}
        privacy_j = {"stance": "privacy_boundary", "position": "x"}
        candidate = ("不会的，那是你的私人内容，由你决定要不要分享。"
                     "不用担心我会觉得你有义务给我。")
        check("安抚性否定不误判义务",
              chat._expression_conflict("你会觉得我有义务吗", privacy_u,
                                        privacy_j, candidate, {}, [], None) == "",
              candidate)
        for compulsion in ("你有义务给我你的私人笔记。",
                           "你应该分享你的私人笔记。",
                           "我不会分享，你有义务给我。"):
            check("真正强迫分享仍被拦截： " + compulsion,
                  chat._expression_conflict("你会觉得我有义务吗", privacy_u,
                                            privacy_j, compulsion, {}, [], None) ==
                  "privacy_obligation", compulsion)
        g11 = Gen([
            {"intent": "chat", "purpose": "privacy", "topic": "私人内容分享",
             "reference": "current", "discourse": "question", "need": "none",
             "focus": "是否有义务", "owner": "user",
             "object_kind": "private_note", "visibility": "private"},
        ], [candidate])
        chat11 = LocalChat(rt, g11, None, None, ps)
        r12 = chat11.say("我不想把我自己的私人笔记给你，你会觉得我有义务吗？")
        check("实际候选经 say 不降级",
              r12["repair"] == "" and r12["expression_quality"] == "normal"
              and r12["reply"] == candidate,
              f"{r12['repair']}/{r12['expression_quality']}/{r12['reply'][:50]}")
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    t_parse_types(); t_metadata_and_ellipsis(); t_negation_and_companionship()
    t_activity_query(); t_activity_states(); t_activity_ownership_guard(); t_ownership_matches(); t_criticism_after_quote(); t_rules_raw_and_restart()
    t_pending_confirmation(); t_recall_event_id(); t_grounded_quote(); t_quote_full_text()
    t_quote_private_shell()
    t_private_history_filtered()
    t_audit_regressions(); t_permission_reexpression(); t_authority_objects()
    t_frame_invariants(); t_frame_invariants_say()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    sys.exit(0 if FAIL == 0 else 1)
