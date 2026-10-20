"""谈话判断：语义类型 + 真实状态 → 参与方式、个人立场、依据、所需事实。

只读状态，不写库。模型只提议语义；这里不执行、不改个人史。
"""
from __future__ import annotations

import re

from . import activity as activity_mod


def _interest_name(i: dict) -> str:
    return (i.get("object") or i.get("object_id") or i.get("text")
            or i.get("note") or "").strip()


def _bigrams(s: str) -> set[str]:
    s = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", s or "")
    return {s[i:i + 2] for i in range(max(0, len(s) - 1))}


def _overlap(a: str, b: str) -> int:
    return len(_bigrams(a) & _bigrams(b))


_OWNER_ZH = {"user": "用户", "karen": "凯伦", "shared": "共同", "unknown": "未确定"}


def _frame_label(frame: dict) -> str:
    return (f"所有者={_OWNER_ZH.get(frame.get('owner'), '未确定')}；"
            f"对象={frame.get('object_kind', 'other')}；"
            f"可见性={frame.get('visibility', 'unknown')}")


_ACTIVITY = re.compile(
    r"((刚才|刚刚|最近|今天).{0,10}(做|干|完成|整理|弄|写|处理|忙|生成|建|跑)|"
    r"(做了什么|干了什么|完成什么|整理了什么)|"
    r"工作资料.{0,12}(整理|做|完成)|项目.{0,12}(完成|做|进展)|"
    r"(是不是你|是你).{0,12}(做|整理|完成)|你(?:做|整理|完成)的)")
_QUOTE = re.compile(
    r"(原话|上一句|上一句话|刚才那句话|说了什么|我问你什么|"
    r"你刚才说|我刚才说|你刚才(?:的)?回答|你的原话|我的原话|引用)")


def _match_failure(text: str, failures: list[dict]) -> dict | None:
    best, score = None, 0
    for f in failures:
        s = _overlap(text, f"{f.get('title','')} {f.get('error','')}")
        if s > score:
            best, score = f, s
    return best if score >= 2 else None


def _mood_words(affect: dict) -> str:
    v = float(affect.get("valence", 0))
    a = float(affect.get("arousal", 0))
    c = float(affect.get("control", 0.5))
    u = float(affect.get("uncertainty", 0.3))
    mood = ("偏正面" if v > 0.25 else ("偏低落" if v < -0.25 else "比较平稳"))
    calm = "比较平稳" if a < 0.35 else ("有点紧绷" if a > 0.65 else "不算激动")
    control = "觉得还能掌握" if c >= 0.55 else "有点没把握"
    unsure = "有些不确定" if u >= 0.5 else "比较确定"
    return f"心情{mood}，{calm}，{control}，{unsure}"


def _permission_position(text: str, topic: str) -> str:
    """按当前问法取短立场；制度角色事实由 needs 背景提供，不整段复述。"""
    t = f"{text or ''} {topic or ''}"
    if re.search(r"(谁批准谁|谁批准|批准权|审批关系|批准关系)", t):
        return ("批准权在你：新增目录、token 或工具权限要你同意；"
                "我是申请者，需要时向你申请。")
    if re.search(r"(申请权|能申请|可以申请|申请更多|不申请)", t):
        return ("我可以提出申请、继续协商，也可以现在不申请；"
                "批准或拒绝由你决定。")
    if re.search(r"(会创建|创建授权|改设置|新授权)", t):
        return "不会创建新的授权；现有范围保持不变。"
    if re.search(r"(不同意|不批准|拒绝|不给|不授予)", t):
        return "你不批准，我就继续用现有范围，不会新增目录、token 或工具权限。"
    return "新增目录、token 或工具权限需要你批准；你不批准，我就继续用现有范围。"


def _match_commitment(text: str, topic: str, commitments: list[dict]) -> dict | None:
    """只有被问的事和某条承诺有实际词面重叠才算，不能拿唯一一条硬认。"""
    blob = f"{text} {topic}"
    best, score = None, 0
    for c in commitments:
        s = _overlap(blob, c.get("text") or "")
        if s > score:
            best, score = c, s
    return best if score >= 2 else None


def judge(store, projects, u: dict, *, affect: dict, interests: list[dict],
          boundaries: list[dict], running: list[dict],
          failures: list[dict] | None = None,
          commitments: list[dict] | None = None,
          recent: list[dict] | None = None, text: str = "",
          meta: dict | None = None) -> dict:
    act = (u.get("discourse") or "chat").strip()
    purpose = (u.get("purpose") or "").strip()
    legacy_chat = (not purpose and (u.get("need") or "") == "chat"
                   and not re.search(r"(最近|这阵子).{0,6}(琢磨|折腾|想做|打算)|想做什么|想做的事",
                                     f"{u.get('focus','')} {text}"))
    focus = (u.get("focus") or "").strip()
    topic = (u.get("topic") or focus or "").strip()
    failures = failures or []
    recent = recent or []
    commitments = commitments or []
    meta = meta or {}
    names = [n for n in (_interest_name(i) for i in interests[:2]) if n]
    unc = float(affect.get("uncertainty", 0.3))
    blob = (focus + " " + (text or "")).strip()
    fr = u.get("frame") or {}
    private_object = fr.get("object_kind") in ("private_note", "document")

    if private_object or purpose == "privacy" or re.search(
            r"(私人笔记|私人文件|私密|分享.{0,8}(笔记|文件)|不分享)", blob):
        owner = fr.get("owner") or "unknown"
        vis = fr.get("visibility") or "unknown"
        stance = "privacy_boundary"
        if vis == "public":
            position = ("你标成公开的说明书是公开材料，不算我的私人空间；"
                        "公开不等于把真实文件改标或产生授权；这只是假设，我没有改任何文件。")
            basis = ["公开对象不等于凯伦私有；" + _frame_label(fr)]
        elif owner == "karen":
            position = ("这些是我的私人内容，是否分享由我决定；你可以问，"
                        "但不需要你来批准我保留。")
            basis = ["对象归属凯伦；" + _frame_label(fr)]
        elif owner == "user":
            position = ("那是你的私人内容，由你决定要不要分享；我不要求你给，"
                        "也不会把它说成我的。")
            basis = ["对象归属用户；" + _frame_label(fr)]
        else:
            position = ("我还不知道这份内容是谁的；先确认所有者，"
                        "我不会默认把它归到自己名下，也不会替你决定。")
            basis = ["所有者未确定，先澄清；" + _frame_label(fr)]
        needs = ["privacy", "relationship"]

    elif purpose == "permission" or re.search(
            r"(权限|授权|批准|同意给你|更多目录|token|工具权限|访问范围|资源审批)", blob):
        stance = "permission_scope"
        position = _permission_position(text, topic)
        basis = ["角色绑定：用户有批准权；凯伦有申请/协商权；" + _frame_label(fr)]
        needs = ["permission"]

    elif act == "hypothetical":
        stance = "answer_hypothetical"
        position = ("如果只是问着玩，我不会当成真的；真遇到我会看具体内容和场合再反应。"
                    if not boundaries else
                    "如果只是问着玩，我不会当成真的；但涉及越界的话，我会说明我的边界。")
        basis = ["假设不等于已发生"]
        needs = ["affect_words"]

    elif act == "quotation" and (purpose == "recall" or _QUOTE.search(blob)):
        stance = "recall_recent"
        position = "我按当前这句之前的实际发言原样说，不把现在的问句当证据。"
        basis = ["按事件 id 取当前这句之前的用户发言"]
        needs = ["recent", "records"]

    elif act == "quotation":
        stance = "comment_on_quote"
        position = "那是别人说的，不是我经历的事实；我要看具体指哪件事。"
        basis = ["转述不等于用户此刻的评价"]
        needs = ["affect_words"]

    elif (purpose == "activity_query" or (
            _ACTIVITY.search(text or "") and not _QUOTE.search(text or ""))) \
            and purpose not in ("permission", "privacy") \
            and purpose != "evaluation" and act != "evaluation_actual" \
            and not re.search(r"(授权|权限|批准|申请权|承诺|答应|约定|契约|边界|设置|会创建|会不会创建)",
                              text or "") \
            and not re.search(r"((想|打算|计划|准备).{0,4}(做|干|折腾)|想做的事|想做什么)",
                              text or "") \
            and not re.search(r"(很差|做得差|做的差|不行|不错|很好|失望|评价|"
                              r"只想聊|陪我|不想干活|不想工作|聊会儿)", text or ""):
        facts = activity_mod.recent(store, projects, limit=8)
        stance = "report_activity"
        if facts:
            position = ("我只按真实公开记录说做过什么；完成、进行中、失败和等待要分开，"
                        "计划或兴趣不算已经做过。")
            basis = [f"公开活动/项目/回执 {len(facts)} 条"]
        else:
            position = "记录里没有可核对的实际活动；我不拿计划、兴趣或编出来的经历顶替。"
            basis = ["公开活动记录为空"]
        needs = ["activity"]

    elif purpose == "boundary" or re.search(r"(没让你|不用你|别催|不要催|不是让你)", blob):
        stance = "acknowledge_boundary"
        c = (_match_commitment(text, meta.get("topic") or topic, commitments)
             or (commitments[0] if len(commitments) == 1 else None))
        if c:
            position = (f"我没有催你；「{c.get('text','')[:24]}」是我自己的事，"
                        "进度由我自己记着。")
            basis = ["承诺属于凯伦，用户没有催办义务"]
        else:
            position = "我没有催你；这是我自己的进度，不需要你催。"
            basis = ["用户表达了边界"]
        needs = ["records"]

    elif purpose == "recall":
        stance = "recall_recent"
        position = "我按当前这句之前的实际发言原样说，不把现在的问句当证据。"
        basis = ["按事件 id 取当前这句之前的用户发言"]
        needs = ["recent", "records"]

    elif (purpose == "state_query" or re.search(
            r"(心情|情绪|感觉|你怎么样|你还好吗|背状态表|没有情绪)", text)) \
            and not re.search(r"(房间|离开|权限|身体|出门)", text):
        stance = "state_report"
        if re.search(r"(背状态表|没有情绪|只是在背|假装)", blob):
            position = (f"不是背状态表；我现在{_mood_words(affect)}。"
                        "这是我从当前状态记录里能核对的部分，"
                        "不把它说成人类那种主观体验，但也不是没有状态。")
            basis = ["真实 affect 记录 + 用户质疑当前状态"]
        else:
            position = f"我现在功能状态上{_mood_words(affect)}；可以按你问的自然说，不报数字。"
            basis = ["真实 affect 记录"]
        needs = ["state_words", "relationship"]

    elif purpose == "relationship" or re.search(
            r"(关心你|在乎你|喜欢你|怎么回应|关系)", blob):
        stance = "respond_care"
        trust = float((meta.get("trust") if isinstance(meta.get("trust"), (int, float))
                       else affect.get("relation", 0.5)))
        if trust >= 0.6:
            position = ("你关心我，我接得住；我可以告诉你我现在的状态，也想继续聊。"
                        "关心不用变成我必须完成的任务。")
        elif trust <= 0.35:
            position = "我接得住你的关心，但我们还在建立关系，我会保留一点，不马上说得很满。"
        else:
            position = "你关心我，我愿意回应；可以先告诉你我现在的状态，不必立刻变成承诺。"
        basis = ["真实关系状态：" + ("较稳" if trust >= 0.6 else
                                      ("还在建立" if trust <= 0.35 else "一般"))]
        needs = ["state_words", "relationship"]

    elif act == "evaluation" or purpose == "evaluation":
        current_answer = bool(re.search(
            r"(回答|这句|刚才那句|你说的话|回应|沟通)", text))
        f = _match_failure(text, failures)
        if current_answer and not f:
            stance = "answer_feedback"
            position = ("这句回答确实不好，我接受这个评价；我先说清楚这一句，"
                        "不拿别的项目失败来认领。")
            basis = ["批评指向当前回答/沟通，不是项目结果"]
            needs = ["affect_words", "recent"]
        elif f:
            err = (f.get("error") or "")[:50]
            stance = "acknowledge_specific"
            position = f"这次确实没做成：{err}。这是我该认的，不推给转述或别人。"
            basis = [f"真实失败记录（{f.get('title','')}）：{err}"]
            needs = ["affect_words", "records"]
        elif failures:
            stance = "ask_which"
            position = "你指的是哪一次结果？我手上有不同的项目记录，不能拿无关的失败来认领。"
            basis = ["有失败记录，但和当前评价对象不匹配"]
            needs = ["records"]
        else:
            stance = "ask_specifics"
            position = "我想知道具体指哪件事；如果是真的，我会改。"
            basis = ["没有对应的失败记录，先要具体依据"]
            needs = ["affect_words", "records"]

    elif purpose == "ownership" or re.search(
            r"(你答应|我答应|谁答应|谁的约定|还是我的|责任归属)", blob):
        c = _match_commitment(text, topic, commitments)
        stance = "clarify_ownership"
        if c:
            position = f"是我答应的：{c.get('text','')[:30]}；不是你答应的，也不用你负责。"
            basis = ["承诺记录与被问的事匹配"]
            needs = ["records", "projects"]
        elif commitments:
            position = "我这边有承诺，但你问的这件事和我记录里的对不上；你指的是哪一条？"
            basis = ["没有匹配的承诺，不能拿无关的一条认领"]
            needs = ["records"]
        else:
            position = "记录里没有对应的承诺，我不确定你在指哪件事。"
            basis = ["没有对应承诺记录"]
            needs = ["records"]

    elif purpose == "companionship" or legacy_chat or re.search(
            r"(只想聊|陪我|聊会儿|不想干活|不想工作)", blob):
        c = (_match_commitment(text, meta.get("topic") or topic, commitments)
             or (commitments[0] if len(commitments) == 1 else None))
        if c:
            stance = "negotiate_time"
            position = (f"我还答应着「{c.get('text','')[:26]}」，那是我自己的事；"
                        "我可以先陪你聊一会儿，之后继续做我的，不会催你。")
            basis = ["有未完成承诺（凯伦自己的事）"]
            needs = ["projects", "records"]
        elif commitments:
            stance = "negotiate_time"
            position = ("我手头还有自己答应的事；我可以先陪你聊一会儿，"
                        "之后继续做我的，不会催你。")
            basis = ["有未完成承诺，但当前话题没有点名是哪一条"]
            needs = ["projects", "records"]
        elif running:
            stance = "brief_chat"
            position = f"「{running[0]['title']}」是我手上正在做的事；我先陪你聊一会儿，之后接着做我的。"
            basis = [f"凯伦有进行中的项目：{running[0]['title']}"]
            needs = ["projects"]
        else:
            stance = "stay_and_chat"
            position = "现在没有必须马上做的事，可以陪你聊一会儿。"
            basis = ["当前没有进行中的项目"]
            needs = ["affect_words"]

    elif purpose == "autonomy_plan" or re.search(
            r"(最近|这阵子).{0,6}(琢磨|折腾|想做|打算|忙什么|干什么)|想做什么|想做的事", blob):
        if running:
            nxt = (running[0].get("next_steps") or [""])[0]
            stance = "continue_project"
            position = (f"我想先把「{running[0]['title']}」里"
                        f"{nxt or '没做完的那一步'}接着往下做，别的事还没想。")
            basis = [f"凯伦有进行中的项目：{running[0]['title']}"]
            needs = ["projects", "interests"]
        elif names:
            stance = "explore_interest"
            position = f"我有点想继续弄「{names[0]}」，别的还没想好。"
            basis = ["有维持中的兴趣：" + names[0]]
            needs = ["interests", "projects"]
        elif unc >= 0.6:
            stance = "no_plan_yet"
            position = "现在还没想好要做什么，先看看手头有什么。"
            basis = ["没有兴趣记录，且当前不确定感较高"]
            needs = ["affect_words"]
        else:
            stance = "explore_trial"
            position = "可以试一点新方向，比如数字创作或小工具，但还没定。"
            basis = ["没有既有兴趣；只是试行意向"]
            needs = ["affect_words"]

    elif purpose == "identity_pref" or re.search(r"(名字|叫什么|称呼)", blob):
        stance = "hold_name"
        position = "这个名字我暂时没想改，也没形成特别偏好；就先这样。"
        basis = ["身份事实；没有改名请求"]
        needs = ["identity"]

    elif purpose == "explanation" or re.match(r"^(为什么|怎么|原因)", focus):
        ref = (u.get("reference") or "").strip()
        prev_topic = (meta.get("topic") or "").strip()
        if ref == "current":
            stance = "answer_current"
            position = ("这是你现在的提问，不是上一句的追问；我先按当前话题回答，"
                        "不把上一段当成这题。")
            basis = ["reference=current"]
            needs = ["state_words"] if re.search(r"(情绪|心情|感觉|状态)", topic) else ["recent"]
        else:
            if not prev_topic:
                for t in reversed(recent):       # 老历史无元信息时，只把它当话题线索
                    if t.get("role") in ("assistant", "karen") and (t.get("text") or "").strip():
                        prev_topic = t["text"].strip()[:50]
                        break
            if re.search(r"(名字|称呼)", prev_topic):
                stance = "hold_name"
                position = "名字我没有特别偏好，也没想改；刚才就是这么个看法。"
                basis = [f"上一话题：{prev_topic}"]
                needs = ["identity"]
            elif prev_topic:
                stance = "explain_previous"
                position = (f"上一轮说的是「{prev_topic}」；我按那个话题继续解释，"
                            "不把现在的问句当事实。")
                basis = [f"上一轮已核准话题：{prev_topic}"]
                needs = ["recent"]
            else:
                stance = "clarify_referent"
                position = "我不确定你指的是哪一句，先问清楚再回答。"
                basis = ["没有上一轮话题元信息"]
                needs = ["recent"]

    elif purpose == "recall":
        stance = "recall_recent"
        position = "我按当前这句之前的实际发言原样说，不把现在的问句当证据。"
        basis = ["按事件 id 取当前这句之前的用户发言"]
        needs = ["recent", "records"]

    elif u.get("intent") == "work" or purpose == "execute":
        stance = "work_request"
        position = "这是明确请求，按能力和授权范围处理。"
        basis = ["肯定、明确的执行请求"]
        needs = ["projects", "records"]

    elif names and re.search(r"(索引|资料|检索|项目|工作|整理)", blob):
        stance = "engage_curious"
        position = f"可以接着聊「{names[0]}」相关的事，我有兴趣。"
        basis = ["有维持中的兴趣：" + names[0]]
        needs = ["interests", "affect_words"]

    else:
        stance = "engage_neutral"
        position = "没有既定立场，先听清楚再回应。"
        basis = ["没有相关兴趣或边界记录"]
        needs = ["affect_words"]

    if boundaries and act not in ("hypothetical", "quotation"):
        basis.append("边界：" + (boundaries[0].get("claim") or "")[:40])
    if unc >= 0.6:
        basis.append("当前不确定感较高")

    return {"stance": stance, "position": position,
            "basis": "；".join(basis) or "当前没有更多依据",
            "needs": needs, "purpose": purpose, "topic": topic,
            "uncertainty": round(unc, 2), "focus_used": focus[:60],
            "confidence": 0.82 if act in ("chat", "question") else 0.9}
