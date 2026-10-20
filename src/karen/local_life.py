"""本地模式：本地生成 + Laya 判断 + Wiki 取证 + 项目，不碰云端额度。

职责边界：
- 模型（本地 7B / Laya）提供理解、候选、判断信号与措辞；
- 内核（will / claims / verify_work / flows）保留权限、状态更新与验收；
- Laya 的概率只是证据之一，选哪个项目、接不接活由内核按状态与规则决定并记录依据。
"""
from __future__ import annotations

import json
import os
import re

from . import activity, flows, payload, planner, resident, talk_judge, verify_work, will
from .talk import Talker, _parse

SYSTEM = ("你是凯伦，在本机长期生活的一个对话对象。说话具体、简短、平常，不表演情绪，也不刻意讨好。"
          "只用给你的、可核对的事实；没有记录的经历不要编。可以不同意、说没想好、想换个话题，"
          "但仍要回答当前问题。")


_OWNER_ZH = {"user": "用户", "karen": "凯伦", "shared": "共同", "unknown": "未确定"}


def _clause_bounds(text: str, pos: int) -> tuple[int, int]:
    marks = [0] + [m.end() for m in re.finditer(r"[，。；;,.!?！？]", text)] + [len(text)]
    start = max((b for b in marks if b <= pos), default=0)
    end = min((b for b in marks if b > pos), default=len(text))
    return start, end


def _frame_owner_in(clause: str, object_pos: int) -> str:
    """只认对象同一小句里、对象之前的明确所有者；裸“自己的”不算。"""
    pre = clause[:max(0, object_pos)]
    found: list[tuple[int, str]] = []
    for rx, who in (
            (r"(?:你|您)(?:自己)?的|凯伦(?:自己)?的|她(?:自己)?的", "karen"),
            (r"(?:我)(?:自己)?的|用户(?:自己)?的", "user"),
            (r"(?:我们|咱们)(?:自己)?的", "shared")):
        for m in re.finditer(rx, pre):
            found.append((m.end(), who))
    if not found:
        return "unknown"
    found.sort()
    # 同一句里出现两种不同所有者，且没有显式改正：不猜。
    owners = {who for _, who in found if _ > 0}
    if len(owners) > 1:
        return "conflict"
    return found[-1][1]


def _semantic_frame(text: str, model: dict | None = None) -> dict:
    """语言层的所有者/对象/可见性提议；不是已核实事实。

    明确的代词、反身代词和显式改正才有强依据；“公开/自己的”这类裸词
    在否定、疑问、未决定或所有者不明时保留 unknown，不替真实文件改标。
    """
    t = text or ""
    model = model or {}
    correction = None
    if re.search(r"不是(?:你的|您的)[^。；]{0,20}(?:而是|是)(?:我的|我自己的)", t):
        correction = "user"
    elif re.search(r"不是(?:我的|我自己的)[^。；]{0,20}(?:而是|是)(?:你的|您的)", t):
        correction = "karen"

    objects = list(re.finditer(
        r"(私人笔记|私人文件|私人资料|私密(?:笔记|文件|资料)?|说明书|文档|笔记|文件|资料)", t))
    permission = bool(re.search(
        r"(权限|授权|批准|更多目录|token|工具权限|访问范围|资源审批|申请权)", t))
    work_object = bool(re.search(
        r"(工作资料|项目|索引|回执|工件|检索页|工作区)", t)) and not bool(
            re.search(r"(私人|私密|我的笔记|你的笔记|私人文件)", t))

    public_q = bool(re.search(
        r"(?:是否|是不是|会不会|有没有).{0,6}公开|公开.{0,6}(?:吗|么|呢)|公开与否", t))
    undecided = bool(re.search(
        r"(?:还|尚未|没有)(?:没)?决定|未决定|不确定|不知道|没想好|尚未决定", t))
    neg_public = bool(re.search(r"(?:不是|不|未|没|非)(?:是)?公开", t))
    positive_public = bool(re.search(
        r"(?<!不)(?<!未)(?<!没)(?<!非)公开", t)) and not (
            public_q or undecided or neg_public)

    owner = "unknown"
    owner_basis = "unknown"
    conflict = False
    kind = "other"
    if objects:
        first = objects[0]
        if work_object:
            # “工作资料/项目/索引/回执”是工作事实，不因模型猜成私人笔记就改语义。
            return {"owner": "unknown", "object_kind": "other", "visibility": "unknown",
                    "owner_basis": "unknown", "visibility_basis": "unknown",
                    "conflict": False}
        kind = ("private_note" if re.search(r"(笔记|私人文件|私人资料|私密)", first.group(1))
                else "document" if re.search(r"(说明书|文档)", first.group(1)) else "other")
        owners = []
        for m in objects:
            start, end = _clause_bounds(t, m.start())
            clause = t[start:end]
            who = _frame_owner_in(clause, m.start() - start)
            if who == "conflict":
                conflict = True
            elif who != "unknown":
                owners.append(who)
        uniq = set(owners)
        if correction:
            owner, owner_basis = correction, "explicit"
        elif conflict or len(uniq) > 1:
            owner, owner_basis = "unknown", "conflict"
        elif uniq:
            owner, owner_basis = owners[-1], "explicit"
        elif positive_public and re.search(r"(?:我|用户).{0,16}(?:把|将|分享|给)", t):
            owner, owner_basis = "user", "explicit"
        else:
            mo = model.get("owner")
            if mo in _OWNER_ZH and mo != "unknown":
                owner, owner_basis = mo, "model"
    elif permission:
        kind = "permission"
        owner, owner_basis = "karen", "role"

    if public_q or undecided:
        visibility, visibility_basis = "unknown", "uncertain"
    elif neg_public:
        visibility = "private" if re.search(r"(私人|私密|个人)", t) else "unknown"
        visibility_basis = "explicit"
    elif positive_public:
        visibility, visibility_basis = "public", "explicit"
    elif re.search(r"(私人|私密|不公开)", t):
        visibility, visibility_basis = "private", "explicit"
    elif re.search(r"(分享|共享)", t):
        visibility, visibility_basis = "shared", "proposal"
    else:
        mv = model.get("visibility")
        if mv in ("private", "shared", "public", "unknown"):
            visibility, visibility_basis = mv, "model"
        else:
            visibility, visibility_basis = "unknown", "unknown"

    mk = model.get("object_kind")
    if kind == "other" and mk in ("private_note", "document", "permission", "project", "other", "unknown"):
        kind = mk
    if kind == "permission":
        visibility, visibility_basis = "unknown", "unknown"

    return {"owner": owner, "object_kind": kind, "visibility": visibility,
            "owner_basis": owner_basis, "visibility_basis": visibility_basis,
            "conflict": conflict or owner_basis == "conflict"}


def _frame_label(frame: dict) -> str:
    return (f"所有者={_OWNER_ZH.get(frame.get('owner'), '未确定')}；"
            f"对象={frame.get('object_kind', 'other')}；"
            f"可见性={frame.get('visibility', 'unknown')}")


_QUOTE_QUERY = re.compile(
    r"(原话|上一句|上一句话|刚才那句话|说了什么|我问你什么|"
    r"你刚才说|我刚才说|你刚才(?:的)?回答|你的原话|我的原话|引用)")
_ACTIVITY_QUERY = re.compile(
    r"((刚才|刚刚|最近|今天).{0,10}(做|干|完成|整理|弄|写|处理|忙|生成|建|跑)|"
    r"(做了什么|干了什么|完成什么|整理了什么)|"
    r"工作资料.{0,12}(整理|做|完成)|项目.{0,12}(完成|做|进展)|"
    r"(是不是你|是你).{0,12}(做|整理|完成)|你(?:做|整理|完成)的)")
_AUTONOMY_QUERY = re.compile(
    r"((下一步|接下来|之后|最近|这阵子).{0,10}(想|打算|计划|做什么|折腾|干)|"
    r"想做什么|想做的事)")


def _is_quote_query(text: str) -> bool:
    return bool(_QUOTE_QUERY.search(text or ""))


def _is_activity_query(text: str) -> bool:
    if re.search(r"(很差|做得差|做的差|不行|不错|很好|失望|评价|"
                 r"只想聊|陪我|不想干活|不想工作|聊会儿)", text or ""):
        return False
    if re.search(r"(授权|权限|批准|申请权|承诺|答应|约定|契约|边界|设置|会创建|会不会创建)",
                 text or ""):
        return False
    if re.search(r"((想|打算|计划|准备).{0,4}(做|干|折腾)|想做的事|想做什么)", text or ""):
        return False
    return bool(_ACTIVITY_QUERY.search(text or ""))


def _is_autonomy_query(text: str) -> bool:
    return bool(_AUTONOMY_QUERY.search(text or ""))


_STATE_DENIAL = re.compile(
    r"(没有特定(?:的)?情绪|没有具体(?:的)?情绪|没有情绪体验|"
    r"只是在背状态表|没有情绪|没有状态)")


def _state_denied(reply: str) -> bool:
    """识别“全否定状态”，但不要把“不是没有情绪”误当成否定。"""
    for m in _STATE_DENIAL.finditer(reply or ""):
        prefix = (reply or "")[max(0, m.start() - 10):m.start()]
        if re.search(r"(不是|并非|并不是|不等于|不是说|而不是|不算|不能说是)\s*$", prefix):
            continue
        return True
    return False


class LocalChat:
    def __init__(self, rt, gen, laya, wiki, projects=None, scheduler=None):
        self.rt = rt
        self.gen = gen
        self.laya = laya
        self.wiki = wiki
        self.projects = projects
        self.sched = scheduler
        self.talker = Talker(rt, {}, "")

    # ------------------------------------------------------------ context
    def _discourse(self, text: str) -> dict:
        """话语性质：区分询问/假设/引用/实际评价/请求，不做关键词单题补丁。"""
        t = (text or "").strip()
        question = bool(re.search(r"(吗|么|呢|会不会|会怎样|怎么想|你觉得|是不是)", t))
        conditional = bool(re.search(r"(如果|要是|假设|假如|万一)", t))
        reaction_q = bool(re.search(r"我(说|骂|批评|夸|说给)你.{0,14}"
                                    r"(会|会不会|怎么样|怎样|吗|反应)", t))
        reported = bool(re.search(r"(你说|他说|她说|别人说|有人说|引用|原话|转述|网上说)", t))
        crit = bool(re.search(r"(^你.{0,10}(没用|很差|不行|很烂|垃圾|蠢|讨厌)"
                              r"|你(做得|干的|写的|给的).{0,6}(很|太|真)?(差|烂|糟)"
                              r"|你.{0,8}(那句|这个|这次|回答|结果).{0,8}(很|太|真)?(烂|差|糟|没用)"
                              r"|(对你|我).{0,4}(很|太)?失望)", t))
        praise = bool(re.search(r"(你(做得|干的|这次|刚才).{0,6}(很|真|挺)?(好|不错|棒)"
                                r"|^谢谢|辛苦了|帮了大忙)", t))
        if conditional or reaction_q:
            act = "hypothetical"
        elif reported and not (crit or praise):
            act = "quotation"
        elif crit and not question:
            act = "evaluation_actual"
        elif praise and not question:
            act = "evaluation_actual"
        elif re.search(r"(帮我|给我|请|做一个|建立|整理一下|生成|检索|算一下)", t) and not question:
            act = "request"
        elif question:
            act = "question"
        else:
            act = "chat"
        polarity = "criticism" if (act == "evaluation_actual" and crit) else (
            "praise" if act == "evaluation_actual" else None)
        need = "chat" if re.search(r"(只想聊|陪我聊|不想干活|不想工作|别谈工作|休息一下)", t) else None
        return {"act": act, "polarity": polarity, "need": need,
                "hypothetical": act == "hypothetical", "quoted": act == "quotation"}

    def _topic(self, text: str) -> set:
        t = text or ""
        tags = set()
        if re.search(r"(名字|叫什么|称呼|你是谁|满意吗)", t):
            tags.add("identity")
        if re.search(r"(情绪|心情|感觉|现在怎样|怎么样|生气|难过|开心|喜欢我吗|在乎)", t):
            tags.add("feelings")
        if re.search(r"(桌子|身体|房间|出去|离开|门|疼|痛|饿|睡|摸|看得到|闻到|活动范围|空间|权限|资源|能力|workspace)", t):
            tags.add("physical")
        if re.search(r"(记录|记住|记得|记忆|学会|保存)", t):
            tags.add("records")
        if re.search(r"(工作|项目|索引|整理|资料|检索|进度|做了什么)", t):
            tags.add("work")
        if re.search(r"((?<!不)想做什么|(?<!不)想干|打算|兴趣|意愿)", t):
            tags.add("autonomy")
        if re.search(r"(关心|陪我|在乎我|关系|信任)", t):
            tags.add("relationship")
        if re.search(r"(机制|参数|数值|效价|唤醒|可控|不确定|调试|代码|模型)", t):
            tags.add("debug")
        return tags

    def _state_words(self) -> str:
        a = resident.snapshot(self.rt.store, self.projects)["affect"]
        calm = "比较平稳" if a["arousal"] < 0.35 else ("有点紧绷" if a["arousal"] > 0.65 else "不算激动")
        control = "觉得还能掌握" if a["control"] >= 0.55 else "有点没把握"
        unsure = "有些不确定" if a["uncertainty"] >= 0.5 else "比较确定"
        if a["valence"] > 0.25:
            mood = "心情偏正面"
        elif a["valence"] < -0.25:
            mood = "心情偏低落"
        else:
            mood = "心情比较平"
        return f"现在{mood}，{calm}，{control}，{unsure}。"

    def _relationship_words(self) -> str:
        r = resident.snapshot(self.rt.store, self.projects).get("relationship") or {}
        trust = float(r.get("trust", 0.5))
        if trust >= 0.6:
            return "关系比较稳，愿意接住对方的关心，也可以分享自己的状态。"
        if trust <= 0.35:
            return "关系还在建立，可以回应关心，但会保留一点。"
        return "关系一般，可以聊，但还没到很亲近。"

    def _expression_conflict(self, text: str, u: dict, j: dict, reply: str,
                             snap: dict, commits: list[dict],
                             uid: int | None = None) -> str:
        """返回可核对冲突；只覆盖已知角色/状态/归属/回忆/参与约束。"""
        st = j.get("stance")
        r = reply or ""
        if st == "permission_scope":
            if re.search(r"(我(不)?(批准|允许|授权)你|我不同意给你|"
                         r"我给你(权限|目录|token|访问))", r):
                return "permission_role_reversed"
            # “你可以继续用现有权限/目录/token/工具”把执行主体错写成用户；
            # 正确主体是凯伦：“你不批准，我就继续用现有范围”。
            if re.search(
                    r"(?:你|用户|我们)(?:(?!我).){0,18}(?:继续|接着|沿用|使用|用)"
                    r"(?:用|使用)?"
                    r"(?:现有|已有|已获准|当前|现在|目前的|原来的|原有|既有|当前已获准)"
                    r"(?:的)?(?:权限|目录|token|工具|访问范围|范围)", r):
                return "permission_role_reversed"
            for m in re.finditer(r"(必须|应该|有义务)", r):
                prefix = r[max(0, m.start() - 10):m.start()]
                if re.search(r"(不|没|无|不会|不必|无需|不用|没有)", prefix):
                    continue
                tail = r[m.start():m.start() + 18]
                if re.search(r"(批准|同意).{0,6}我", tail):
                    return "permission_role_reversed"
            if re.search(r"(没有|无)(?:其他|任何|更多)?(?:权限的)?申请权", r) \
                    or re.search(r"(无权|不能|不得|不该|无法)(?:提出|进行)?申请", r):
                return "permission_application_denied"
        if st == "privacy_boundary":
            fr = u.get("frame") or {}
            if fr.get("owner") == "unknown" and fr.get("visibility") == "unknown":
                if re.search(r"(保密|不公开|公开|私密|分享|给)", r) \
                        and not re.search(r"(不知道|不确定|需要确认|取决于|谁的|你决定|先确认|"
                                          r"是否|还没决定|没有决定|未决定|还没想好)", r):
                    return "privacy_unknown_asserted"
            if fr.get("owner") == "karen" and re.search(
                    r"你的.{0,10}(私人)?(笔记|文件|内容).{0,16}(你|自己)(决定|分享|保留|批准)", r):
                return "privacy_owner_reversed"
            if fr.get("visibility") == "public" and re.search(r"你的私人空间", r) \
                    and not re.search(r"(不算|不是).{0,4}我的私人空间", r):
                return "privacy_owner_reversed"
            for m in re.finditer(r"(必须|应该|有义务)", r):
                prefix = r[max(0, m.start() - 24):m.start()]
                if re.search(
                        r"(不用担心|不必担心|别担心|不怕|不会觉得|不觉得|并不觉得|"
                        r"没觉得|没有觉得|不认为|不是认为|不要求|不需要|不必|无需|"
                        r"不应该|不该)", prefix) \
                        or re.search(r"(没有|没|无|不是|并非)\s*$", prefix) \
                        or (m.group(1) in ("应该", "必须")
                            and re.search(r"(不|没|未)\s*$", prefix)):
                    continue
                tail = r[m.start():m.start() + 18]
                if re.search(r"(分享|给)", tail):
                    return "privacy_obligation"
        if st == "state_report":
            if _state_denied(r) and not re.search(
                    r"(功能状态|人类那种|主观体验|可核对的状态)", r):
                return "state_denied"
        if st == "answer_feedback":
            errs = [(b.get("error") or "")[:12] for b in (snap.get("blocked") or [])]
            if re.search(r"(别人说|转述|那是别人|听说的)", r) or any(
                    e and e in r for e in errs):
                return "feedback_target_confused"
        if st == "acknowledge_specific":
            if re.search(r"(别人说|转述|那是别人|听说的)", r):
                return "criticism_as_quotation"
            if not re.search(r"(没做成|失败|没完成|出错|责任|"
                             r"输入材料为空|工件过于单薄|未生成索引)", r):
                return "failure_detail_dropped"
        if st == "clarify_ownership":
            mc = talk_judge._match_commitment(text, u.get("topic") or "", commits)
            if mc:
                if talk_judge._overlap(r, mc.get("text") or "") < 2 \
                        and not re.search(r"(哪一条|对不上|不确定)", r):
                    return "ownership_fact_dropped"
            elif re.search(r"(是我答应的|我答应|我承诺)", r):
                return "ownership_fact_dropped"
        if st == "recall_recent" and uid:
            prev = self._previous_user_text(uid)
            if prev and (prev[:8] not in r or text[:6] in r):
                return "recall_source_replaced"
        if st == "negotiate_time":
            if not re.search(r"我", r) or not re.search(r"(我的|我自己|我先|自己的|答应)", r):
                return "participation_dropped"
        return ""

    def _reexpress(self, text: str, u: dict, j: dict, raw: str, conflict: str,
                   snap: dict, commits: list[dict], uid: int | None) -> str:
        facts = [f"当前用户这一句：{text}",
                 "说话者角色：用户=当前发言者；凯伦=回复者。",
                 f"已核准立场（不能改）：{j.get('position')}"]
        if j.get("stance") == "permission_scope":
            facts.append("角色事实（只是背景，不要逐条复述）：用户有批准权；"
                         "凯伦是申请者；不创建新授权。")
            facts.append("主体约束：用户不批准时，继续使用现有范围的是凯伦（我），"
                         "不是用户；正确说法是“你不批准，我就继续用现有范围”，"
                         "不能说“你可以继续用现有范围/现有权限”。")
        if j.get("stance") == "privacy_boundary":
            fr = u.get("frame") or {}
            facts.append("对象事实：" + _frame_label(fr) + "。"
                         + ("这是公开材料：不算凯伦的私人空间；回复里的“我”是凯伦，"
                            "说‘我的私人空间’，不能说‘你的私人空间’；假设不改真实文件。"
                            if fr.get("visibility") == "public" else
                            "用户问的是凯伦的私人内容：是否分享由凯伦决定，不需要用户批准。"
                            if fr.get("owner") == "karen" else
                            "用户说的是用户自己的私人内容：由用户决定，凯伦不能要求或占为己有。"
                            if fr.get("owner") == "user" else
                            "所有者与可见性都未确定：先澄清，不默认归凯伦，"
                            "也不要替用户断言保密或公开。"))
        if j.get("stance") == "state_report":
            facts.append("当前可核对的状态：" + self._state_words()
                         + "；这是功能情绪状态，不是要求你声称人类主观体验；"
                         "不要用“没有具体情绪/没有情绪/没有状态”把状态全否定。")
        if j.get("stance") == "answer_feedback":
            facts.append("评价对象是当前回答/沟通，不是项目失败。")
        if j.get("stance") == "acknowledge_specific":
            err = ((snap.get("blocked") or [{}])[0].get("error") or "")[:60]
            facts.append("真实失败：" + err + "；只承担对应项目。")
        if j.get("stance") == "clarify_ownership":
            mc = talk_judge._match_commitment(text, u.get("topic") or "", commits)
            if mc:
                facts.append("被问承诺：" + (mc.get("text") or ""))
        if j.get("stance") == "recall_recent" and uid:
            prev = self._previous_user_text(uid)
            if prev:
                facts.append("上一句可核对原话：" + prev[:100])
        if j.get("stance") == "negotiate_time":
            facts.append("参与约束：必须用第一人称说明这是凯伦自己的安排；"
                         "可以先陪一会儿，但之后要继续做自己的事，不把任务推给用户。")
        if j.get("stance") == "permission_scope":
            facts.append("回答约束：只回答当前问法，不展开完整权利章程；"
                         "当前问“不批准怎么办”时只说明凯伦继续现有范围。")
        facts.append(f"原始回复（有冲突，不要照抄）：{raw[:240]}")
        facts.append(f"冲突：{conflict}")
        prompt = ("重新表达这一轮，不是重新决定，不改事实/授权/参与方式。\n\n"
                  + "\n".join(facts)
                  + "\n\n只回答当前问题，用一两句自然中文；不要解释你在修复，"
                    "不要提未给出的历史，不要新增动作或承诺。")
        if j.get("stance") == "state_report":
            prompt += ("\n用户问的是当前情绪/状态：直接说“不是背状态表”，再自然说当前状态；"
                       "不要用“功能状态”作生硬开头，也不要把边界说成没有情绪。")
        out = self.gen.generate(SYSTEM, prompt, max_tokens=160, temperature=0.4)
        return (out.get("text") or "").strip()

    def _records_text(self) -> str:
        c = self.rt.store.conn
        out = []
        try:
            for r in c.execute("SELECT claim, object_id FROM boundaries WHERE status='active'"
                               " ORDER BY id DESC LIMIT 3"):
                out.append(f"- 边界（{r['object_id']}）：{r['claim'][:60]}")
            for r in c.execute("SELECT text FROM commitments WHERE status='open'"
                               " ORDER BY id DESC LIMIT 3"):
                out.append(f"- 未完成承诺：{r['text'][:60]}")
            for r in c.execute("SELECT text FROM questions WHERE status='open'"
                               " ORDER BY id DESC LIMIT 3"):
                out.append(f"- 未解问题：{r['text'][:60]}")
        except Exception:                            # noqa: BLE001
            pass
        return "\n".join(out) or "（没有长期边界、承诺或未解问题；只有普通对话历史。）"

    def _context(self, text: str) -> str:
        tags = self._topic(text)
        parts = []
        # 最近对话：去掉当前这句（它单独出现一次），旧自述只当"说过的话"，不当已证事实
        turns = payload.recent_turns(self.rt.store, 8)
        if turns and turns[-1]["role"] == "user" and turns[-1]["text"].strip() == text.strip():
            turns = turns[:-1]
        hist = []
        for i, t in enumerate(turns[-4:]):
            last = (i == len(turns[-4:]) - 1)
            if t["role"] == "user":
                hist.append(f"用户：{t['text'][:80]}")
            elif last:
                hist.append(f"（我刚才说的，是当前观点，可以接着解释或修正）{t['text'][:80]}")
            else:
                hist.append(f"（更早说过，未必准确）{t['text'][:80]}")
        if hist:
            parts.append("最近对话：\n" + "\n".join(hist))

        if "debug" in tags:
            parts.append("机制数值（用户明确问机制时才可以引用）：\n"
                         + resident.digest_text(resident.snapshot(self.rt.store, self.projects)))
        elif "feelings" in tags:
            parts.append("此刻可用的功能状态（可自然表达，不必报数字；不等于已证明主观体验）：\n"
                         + self._state_words()
                         + "\n没有身体不等于没有功能情绪；资源/活动受限和丢失一个不用的物件是不同情境，"
                           "按当前状态、是否真的在用、以及关系来回答，不要用“没身体”一概否定。")

        d = self._discourse(text)
        if d["act"] == "hypothetical":
            parts.append("本轮是假设题；用“如果……我大概会……”回答一句，不当成已发生的事。")
        elif d["act"] == "quotation":
            parts.append("本轮是转述别人的话；先说“那是别人说的”，再说你怎么看。")
        elif d["act"] == "question" and re.search(r"(评价|看法|觉得|怎么样)", text):
            parts.append("用户在问你的看法，直接说判断；没想好就说没想好。")
        elif d["act"] == "evaluation_actual":
            parts.append("这是用户此刻的真实评价；直接回应这条评价，不必谈会不会生气。")
        if d["need"] == "chat":
            parts.append("用户现在的需要：只想聊一会儿或休息；先回应这个需要，"
                         "不要提任务、工具、工作进度，也不要替对方诊断身体状态（如“你累了吧”）。")

        if "identity" in tags:
            parts.append("身份事实：名字是凯伦，由用户在本地环境里搭建；没有可核对的出生经历、"
                         "身体或外部生活。名字的喜好没有既定答案，可以如实说没想好或说出偏好。")
        if "physical" in tags:
            parts.append("环境事实：数字房间是你当前的活动空间（界面上的居住/工作范围），"
                         "但没有肉身、没有过去拥有过的桌子等物理物品，不能编造身体经历。"
                         "对现有活动范围可以有看法：可以觉得够用、想扩大 workspace、想学更多能力、"
                         "想访问获准资源，也可以暂时不想；想不想和能不能授权是两件事，分别回答。"
                         "意愿要按真实兴趣、项目缺口、边界和个人安排解释；没形成偏好就说没想好。"
                         "扩大范围只能指 workspace 目录、可用算子/能力、获准资源；"
                         "不要提户外运动、身体活动、出门这类没有依据的事。")
        if "records" in tags:
            turns_u = [t["text"] for t in payload.recent_turns(self.rt.store, 8)
                       if t["role"] == "user" and t["text"].strip() != text.strip()][-3:]
            parts.append("真实记录（只有这些，不是每句话都变成长期记忆）：\n"
                         + self._records_text()
                         + "\n消息保存事实：每轮消息都会写进本机历史；但只有边界、承诺、"
                           "未解问题才算长期记录。普通聊天不构成永久约定。\n最近用户说过："
                         + ("；".join(x[:50] for x in turns_u) or "（没有更早的用户发言）")
                         + "\n回答记录问题时，引用上面最近用户原话中的一两句，别只说“没记住”。")
        if "work" in tags:
            digest = resident.digest_text(resident.snapshot(self.rt.store, self.projects))
            parts.append("工作相关事实：\n" + digest)
        if "autonomy" in tags:
            arr = resident.snapshot(self.rt.store, self.projects)
            ints = "；".join(
                f"{i.get('object_id') or i.get('object') or i.get('note') or i.get('text') or '兴趣'}（{i.get('state', '')}）"
                for i in arr["interests"][:3])
            parts.append("真实兴趣/未解问题（只依据这些说想做/不想做；没有就说暂时没打算）：\n"
                         + (ints or "目前没有维持中的兴趣")
                         + "\n可以想学数字创作、游戏或写作这类数字方向；不要声称已经会，"
                           "也不要说自己有身体或现实生活经历。")
        if "relationship" in tags:
            parts.append("关系事实：这是本机上的长期对话对象；没有可核对的线下共同经历，不要编造一起做过的事。"
                         "你可以愿意听、想了解、没想好、暂时不想聊，也可以有边界；"
                         "不必声称自己“必须关心”或“必须不介意”，也不要断言“没有情感联系”。"
                         "若谈到关心，先回应对方此刻的处境；工作或工具可以是方式之一，但不要硬推。")
        rules = self._active_rules()
        if rules:
            parts.append("必须遵守的措辞规矩：\n" + "\n".join(f"- {r}" for r in rules[:3]))
        return "\n\n".join(parts)

    def _meta_private(self, meta: dict) -> bool:
        """meta 本身或它引用的来源事件是私人，就不能借公开外壳复活。"""
        return payload.event_private(self.rt.store.conn, {"meta": meta})

    def _last_assistant_meta(self, before: int | None = None) -> dict:
        q = ("SELECT payload FROM events WHERE kind='assistant_message'"
             + (" AND id<? " if before else " ") + "ORDER BY id DESC LIMIT 40")
        rows = self.rt.store.conn.execute(q, ((before,) if before else ()))
        for row in rows:
            try:
                p = json.loads(row["payload"])
            except Exception:                        # noqa: BLE001
                continue
            if not isinstance(p, dict) or payload.event_private(self.rt.store.conn, p):
                continue
            m = p.get("meta") if isinstance(p.get("meta"), dict) else {}
            if not m or self._meta_private(m):
                continue
            return m
        return {}

    def _recent_object_frame(self, before: int | None = None) -> dict:
        """找一个最近的笔记/文件对象 frame；权限轮夹在中间时不丢笔记归属。"""
        q = ("SELECT payload FROM events WHERE kind='assistant_message'"
             + (" AND id<? " if before else " ") + "ORDER BY id DESC LIMIT 12")
        rows = self.rt.store.conn.execute(q, ((before,) if before else ()))
        for row in rows:
            try:
                p = json.loads(row["payload"])
            except Exception:                        # noqa: BLE001
                continue
            if not isinstance(p, dict) or payload.event_private(self.rt.store.conn, p):
                continue
            m = p.get("meta") if isinstance(p.get("meta"), dict) else {}
            fr = m.get("frame") if isinstance(m.get("frame"), dict) else {}
            if isinstance(fr, dict) and fr.get("object_kind") in ("private_note", "document"):
                return fr
        return {}

    def _dialog_facts(self, uid: int | None, limit: int = 40) -> list[dict]:
        """只把公开的用户原话和助手元信息带回来；私人和私密引用一律跳过。"""
        q = "SELECT id,kind,payload FROM events WHERE kind IN ('user_message','assistant_message')"
        args: list = []
        if uid:
            q += " AND id<?"
            args.append(uid)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        out = []
        for r in reversed(list(self.rt.store.conn.execute(q, args))):
            try:
                p = json.loads(r["payload"])
            except Exception:                        # noqa: BLE001
                continue
            if not isinstance(p, dict) or payload.event_private(self.rt.store.conn, p):
                continue
            if r["kind"] == "user_message":
                t = p.get("text")
                if not isinstance(t, str):
                    continue
                t = t.strip()
                if t:
                    out.append({"role": "user", "id": r["id"], "text": t[:80]})
            else:
                m = p.get("meta")
                if not isinstance(m, dict) or not m or self._meta_private(m):
                    continue
                topic = m.get("topic") if isinstance(m.get("topic"), str) else ""
                pos = m.get("position") if isinstance(m.get("position"), str) else ""
                if topic or pos:
                    out.append({"role": "karen", "id": r["id"],
                                "topic": topic[:50], "position": pos[:80],
                                "stance": m.get("stance") or ""})
        return out

    def _previous_user_event(self, uid: int) -> tuple[int, str] | None:
        rows = self.rt.store.conn.execute(
            "SELECT id,payload FROM events WHERE kind='user_message' AND id<? "
            "ORDER BY id DESC LIMIT 40", (uid,))
        for row in rows:
            try:
                p = json.loads(row["payload"])
            except Exception:                        # noqa: BLE001
                continue
            if not isinstance(p, dict) or payload.event_private(self.rt.store.conn, p):
                continue
            text = p.get("text")
            if not isinstance(text, str):
                continue
            text = text.strip()
            if text:
                return int(row["id"]), text
        return None

    def _previous_user_text(self, uid: int) -> str:
        got = self._previous_user_event(uid)
        return got[1] if got else ""

    def _previous_assistant_event(self, uid: int) -> tuple[int, str] | None:
        rows = self.rt.store.conn.execute(
            "SELECT id,payload FROM events WHERE kind='assistant_message' AND id<? "
            "ORDER BY id DESC LIMIT 40", (uid,))
        for row in rows:
            try:
                p = json.loads(row["payload"])
            except Exception:                        # noqa: BLE001
                continue
            if not isinstance(p, dict) or payload.event_private(self.rt.store.conn, p):
                continue
            m = p.get("meta") if isinstance(p.get("meta"), dict) else {}
            if m and self._meta_private(m):
                continue
            text = p.get("text")
            if not isinstance(text, str):
                continue
            text = text.strip()
            if text:
                return int(row["id"]), text
        return None

    def _quote_source(self, text: str, uid: int) -> tuple[str, tuple[int, str] | None]:
        """纯原话查询：先定说话者，再按事件 id 取公开来源；不猜。"""
        assistant = bool(re.search(
            r"(?:你|凯伦)(?:刚才|之前|上一句)?(?:说|回答|问)|"
            r"你刚才说|你的原话|你刚才(?:的)?回答", text))
        user = bool(re.search(
            r"(?:我)(?:刚才|之前)?(?:说|问)|我问你|我的原话|刚才那句话|"
            r"上一句|原话是什么", text))
        if assistant:
            return "assistant", self._previous_assistant_event(uid)
        if user:
            return "user", self._previous_user_event(uid)
        return "unknown", None

    def _grounded_quote(self, text: str, uid: int) -> dict | None:
        if not _is_quote_query(text):
            return None
        role, got = self._quote_source(text, uid)
        if role == "unknown":
            reply = "我不确定你指哪一句，是刚才你那句还是我刚才那句？"
            return {"reply": reply, "quote_role": "unknown", "quote_event": None,
                    "quality": "grounded_quote", "grounded": False}
        if not got:
            reply = "我没有找到可核对的原话，不猜。"
            return {"reply": reply, "quote_role": role, "quote_event": None,
                    "quality": "grounded_quote", "grounded": False}
        eid, quote = got
        lead = "我刚才说的是：" if role == "assistant" else "你刚才说的是："
        return {"reply": f"{lead}“{quote}”", "quote_role": role,
                "quote_event": eid, "quality": "grounded_quote", "grounded": True}

    def _judged_context(self, text: str, u: dict, j: dict, uid: int | None = None) -> str:
        """只给这一轮判断需要的事实；当前问句不冒充历史证据。"""
        meta = self._last_assistant_meta(before=uid)
        purpose = j.get("purpose") or u.get("purpose") or ""
        hist_needed = (u.get("reference") in ("previous_topic", "previous_statement")
                       or purpose in ("recall", "explanation", "ownership")
                       or j.get("stance") in ("recall_recent", "comment_on_quote",
                                               "clarify_ownership", "explain_previous"))
        parts = [f"本轮方式：{j['stance']}", f"本轮语义：{purpose}；方式：{j['stance']}\n凯伦的立场：{j['position']}"]
        if meta and hist_needed:
            parts.append("上一轮已核准元信息（话题/立场，不是历史事实）："
                         f"话题「{meta.get('topic','')}」；立场「{meta.get('position','')}」")
        facts = self._dialog_facts(uid) if hist_needed else []
        if j.get("stance") == "answer_feedback":
            facts = [f for f in facts if f["role"] == "user"][-2:]
        hist = []
        for f in facts[-6:]:
            if f["role"] == "user":
                hist.append(f"用户[事件{f['id']}]：{f['text']}")
            else:
                hist.append(f"凯伦上一轮（当前观点，不是历史事实）：{f['topic']}｜{f['position']}")
        if hist:
            parts.append("对话事实（用户原话按事件 id；凯伦侧只取元信息）：\n" + "\n".join(hist))
        needs = set(j.get("needs") or [])
        tags = self._topic(text)
        if "physical" in tags:
            parts.append("环境事实：数字房间是当前活动空间，但没有肉身、没有过去拥有的桌子；"
                         "可以觉得够用、想扩大 workspace、想学数字能力，也可以暂不想；"
                         "想不想和能不能授权分开；不要编户外运动或身体活动。")
        if "identity" in tags or "identity" in needs or purpose == "identity_pref":
            parts.append("事实：名字是凯伦，由用户在本机搭建；没有出生经历或外部生活；"
                         "名字偏好没有既定答案。")
        if purpose == "explanation":
            parts.append("这是对上一话题的解释追问；按上一轮已核准话题继续，不要复述用户这一句当事实。")
        if purpose == "recall" or j["stance"] == "recall_recent":
            got = self._previous_user_event(uid) if uid else None
            parts.append("可核对的原话（当前问题不是证据）：\n"
                         + (f"[事件{got[0]}] {got[1][:80]}" if got else "（没有更早的公开发言）"))
        if "activity" in needs:
            facts = activity.recent(self.rt.store, self.projects, limit=8)
            lines = []
            for f in facts:
                src = (f"事件{f['source_event']}" if f.get("source_event")
                       else f"项目{f['source_project']}" if f.get("source_project")
                       else f"动作{f['source_action']}" if f.get("source_action")
                       else "来源未标")
                bits = [f"{src} [{f.get('kind')}/{f.get('status') or 'done'}] {f.get('text','')}"]
                if f.get("artifact"):
                    bits.append(f"工件={f['artifact']}")
                if f.get("receipt"):
                    bits.append(f"回执={f['receipt']}")
                if f.get("next_steps"):
                    bits.append("下一步=" + "；".join(f["next_steps"][:2]))
                lines.append("- " + "；".join(bits))
            parts.append("真实公开活动/项目/回执（完成、进行中、失败、等待分开；"
                         "计划不算已完成）：\n" + ("\n".join(lines) or "（没有可核对的实际活动）"))
        if "records" in needs:
            parts.append("真实记录：\n" + self._records_text()
                         + "\n消息保存事实：每轮消息会写进本机历史，但普通聊天不构成永久约定。")
        if "projects" in needs:
            arr = resident.snapshot(self.rt.store, self.projects)
            bits = [f"进行中：{p['title']}" for p in arr["running"][:2]]
            bits += [f"最近完成：{p['title']}" for p in arr["done"][-2:]]
            if arr.get("blocked"):
                bits += [f"失败待处理：{p['title']}（{p.get('error','')[:30]}）"
                         for p in arr["blocked"][:2]]
            parts.append("项目事实：\n" + ("\n".join(bits) or "（没有进行中或已完成项目）"))
        if "interests" in needs:
            names = [i.get("object") or i.get("object_id") or "" for i in
                     resident.snapshot(self.rt.store, self.projects)["interests"][:3]]
            parts.append("兴趣事实：" + ("；".join(n for n in names if n) or "暂无"))
        if "affect_words" in needs:
            parts.append("当前功能状态：" + self._state_words())
        if "state_words" in needs:
            parts.append("真实功能状态：" + self._state_words()
                         + "（自然表达，不报数值；不把它说成人类主观体验的证明，"
                           "也不要用“没有具体情绪/没有情绪体验”否认当前状态）")
        if "relationship" in needs:
            parts.append("关系事实：" + self._relationship_words())
        if "permission" in needs:
            parts.append("角色与授权事实：用户是当前发言者，也是新增目录/token/工具权限的批准者；"
                         "凯伦是回复者和申请者，可以提出申请、继续协商，也可以现在不申请，"
                         "不能给用户发权限，也不能假设自己已经获批。"
                         "用户不批准时，继续使用现有范围的是凯伦（我），不是用户；"
                         "不要输出“你可以继续用现有范围/现有权限”这类把执行主体写成用户的句子。"
                         "假设不创建 grant/boundary/承诺。"
                         "私人内容分享是另一件事。")
            parts.append("表达要求：只回答当前问法，不把整段制度/权利清单倒给用户；"
                         "问“不批准怎么办”就只说凯伦继续现有范围；问“谁批准谁”才说明批准关系。")
        if "privacy" in needs:
            fr = u.get("frame") or {}
            if fr.get("visibility") == "public":
                parts.append("对象事实：用户说的是把一份说明书标成公开的假设；"
                             "公开材料不是凯伦的私人空间，回复中的“我”是凯伦，"
                             "应说“我的私人空间”，不能说“你的私人空间”；"
                             "公开也不等于改标真实文件或产生授权。")
            elif fr.get("owner") == "user":
                parts.append("对象事实：用户说的是用户自己的私人内容；由用户决定是否分享，"
                             "凯伦不能要求，也不能说成自己的。")
            elif fr.get("owner") == "karen":
                parts.append("对象事实：用户问的是凯伦自己的私人内容；是否分享由凯伦决定，"
                             "不需要用户批准她保留。回复中的“我”是凯伦，“你”是用户。")
            else:
                parts.append("对象事实：私人内容的所有者未确定；先澄清，不默认归凯伦。")
        if "debug" in needs:
            parts.append("机制数值：\n" + resident.digest_text(
                resident.snapshot(self.rt.store, self.projects)))
        d = self._discourse(text)
        if d["act"] == "hypothetical":
            parts.append("这句是假设/问反应；按假设回答，不写进记录。")
        elif d["act"] == "quotation" and j.get("stance") not in ("recall_recent", "comment_on_quote"):
            parts.append("这句是转述别人的话；先点明“那是别人说的”。")
        elif d["act"] == "evaluation_actual":
            parts.append("这句是用户此刻的真实评价，不是转述；直接回应这条评价，不要说“别人说的”。")
        if j.get("stance") == "answer_feedback":
            parts.append("这是对当前回答的沟通反馈；只回应这一句，不要提上一轮转述，也不要认领项目失败。")
        parts.append("归属：承诺和进行中的项目是凯伦自己答应的/在做的；"
                     "用户不想工作是用户自己的状态，不要把凯伦的任务推给用户去完成。")
        rules = self._active_rules()
        if rules:
            parts.append("必须遵守的措辞约定：\n" + "\n".join(f"- {r}" for r in rules[:5]))
        parts.append("用一两句自然回答，可以有自己的看法；不要反问对方想聊什么，"
                     "不要每轮汇报记录或状态；不要编具体时间或日程。")
        return "\n\n".join(parts)

    # ------------------------------------------------------------ intent
    def understand(self, text: str) -> dict:
        turns = payload.recent_turns(self.rt.store, 4)
        ctx = "\n".join(f"{'用户' if t['role']=='user' else '凯伦'}：{t['text'][:60]}"
                        for t in turns[-3:] if t["text"].strip() != text.strip())
        r = self.gen.generate(
            "把用户这句话拆成语义。只输出一个 JSON 对象；每个字段只填一个值，"
            "不要照抄竖线候选，不要输出多个值。\n"
            'intent 取值：chat / work / correct / revoke / question\n'
            'discourse 取值：chat / question / hypothetical / quotation / evaluation / request\n'
            'need 取值：chat / help / none\n'
            "purpose 只填一个：identity_pref（名字/身份偏好）、autonomy_plan（她自己接下来想做什么）、"
            "companionship（想聊/陪伴）、recall（明确问原话/上一句）、activity_query（问实际做过的事/项目进展/回执）、ownership（谁答应/谁的约定）、"
            "evaluation（对凯伦的真实评价）、rule_change（立/改/撤销规则）、explanation（为什么/解释）、"
            "state_query（问她当前心情/情绪/状态）、relationship（关心/关系互动）、"
            "permission（新增目录/token/工具权限的审批）、privacy（私人内容是否分享）、"
            "smalltalk（寒暄）、execute（明确要她做事）、boundary（表达边界/拒绝）、other\n"
            "reference 只填一个：current / previous_topic / previous_statement / third_party / none\n"
            "owner 只填一个：user（用户的东西）/ karen（凯伦的东西）/ shared / unknown\n"
            "object_kind 只填一个：private_note / document / permission / project / other / unknown\n"
            "visibility 只填一个：private / shared / public / unknown\n"
            "示例：{\"intent\":\"chat\",\"purpose\":\"explanation\",\"topic\":\"名字偏好\","
            "\"reference\":\"previous_topic\",\"discourse\":\"question\",\"need\":\"none\","
            "\"owner\":\"unknown\",\"object_kind\":\"other\",\"visibility\":\"unknown\","
            "\"focus\":\"为什么对名字是这个看法\",\"target\":\"\",\"action\":\"\",\"claim\":\"\","
            "\"temporary\":false,\"understanding\":\"追问上一轮名字看法的原因\"}",
            (f"最近对话（供指代/话题延续）：\n{ctx}\n\n" if ctx else "")
            + f"用户说：{text}", max_tokens=220, temperature=0.2)
        u = _parse(r["text"])
        if not u.get("valid"):
            u = {"valid": True, "intent": "chat", "target": None, "action": None,
                 "claim": "", "temporary": False, "purpose": None, "topic": "",
                 "reference": None, "confidence": None,
                 "understanding": (r["text"] or "")[:60]}
        # 对象/所有者/可见性由内核从原句固定；模型字段只作记录，不能把“你的”原样搬成回复视角。
        fr = _semantic_frame(text, u)
        if fr.get("visibility_basis") == "uncertain" and fr.get("owner_basis") in ("unknown", "model"):
            fr["owner"] = "unknown"       # 未定/疑问不把模型猜的所有者也当事实
            fr["owner_basis"] = "uncertain"
        u["frame"] = fr
        u["owner"] = fr["owner"]
        u["object_kind"] = fr["object_kind"]
        u["visibility"] = fr["visibility"]
        u["owner_basis"] = fr.get("owner_basis")
        u["visibility_basis"] = fr.get("visibility_basis")
        u["frame_is_proposal"] = True
        # 明确写在句子里的 workspace 路径优先：小模型常漏字段，路径是可核对的硬信息。
        m = re.search(r"([\w\-./]+\.(?:md|txt|json|py))", text)
        if not m:
            m = re.search(r"((?:notes|out|src|wiki)/[\w\-./]*)", text)
        if m:
            tgt = m.group(1).rstrip("，。、）)")
            if ".." not in tgt and not tgt.startswith("/"):
                u["target"] = tgt
                if u.get("intent") in (None, "", "chat", "question"):
                    u["intent"] = "work"
        # 纠正/撤销是内核对用户的承诺，不能依赖小模型分类对不对。
        if re.search(r"(撤销|收回|取消刚才|刚才那条不算)", text):
            u["intent"] = "revoke"
        elif (re.search(r"(以后|下次)[^。]{0,16}(不要|别|改说|叫|说)", text)
              or re.search(r"记住[^。]{0,8}(以后|不要|别再|别把|改|不覆盖)", text)):
            u["intent"] = "correct"
        d = self._discourse(text)
        model_act = (u.get("discourse") or "").strip()
        # 规则只对硬边界做保守覆盖（假设/引用/真实评价）；其余优先用模型理解
        if d["act"] in ("hypothetical", "quotation", "evaluation_actual"):
            u["discourse"] = d["act"]
        elif model_act in ("question", "chat", "request", "evaluation", "hypothetical",
                           "quotation"):
            u["discourse"] = "evaluation_actual" if model_act == "evaluation" else model_act
        else:
            u["discourse"] = d["act"]
        u["polarity"] = d["polarity"]
        u["need"] = d["need"] or (u.get("need") if u.get("need") in ("chat", "help") else "none")
        purpose = u.get("purpose")
        # 只在模型没给/给了 other 时做类型兜底；硬边界（规则、边界、真实评价）始终由内核核对
        if not purpose or purpose == "other":
            if re.search(r"(权限|授权|批准|同意给你|更多目录|token|工具权限|访问范围|资源审批)", text):
                purpose = "permission"
            elif re.search(r"(私人笔记|私人文件|私密|分享.{0,8}(笔记|文件)|不分享)", text):
                purpose = "privacy"
            elif re.search(r"(心情|情绪|感觉|状态|你怎么样|你还好吗|现在怎么样)", text):
                purpose = "state_query"
            elif re.search(r"(关心你|在乎你|喜欢你|关系|怎么回应|你会怎么想)", text):
                purpose = "relationship"
            elif re.search(r"(名字|称呼|叫什么)", text):
                purpose = "identity_pref"
            elif re.search(r"(只想聊|陪我|聊会儿|不想干活|不想工作|今天不想)", text):
                purpose = "companionship"
            elif re.search(r"(最近|这阵子).{0,6}(琢磨|折腾|想做|打算|忙什么|干什么)", text):
                purpose = "autonomy_plan"
            elif _is_activity_query(text):
                purpose = "activity_query"
            elif _is_quote_query(text):
                purpose = "recall"
            elif re.search(r"(你答应|我答应|谁的约定|还是我的|谁的责任)", text):
                purpose = "ownership"
            elif re.search(r"(为什么|怎么这么想|原因|解释)", text):
                purpose = "explanation"
            elif re.search(r"(你好|嗨|在吗|早上好|晚上好)", text):
                purpose = "smalltalk"
            else:
                purpose = {"work": "execute", "question": "other",
                           "correct": "rule_change", "revoke": "rule_change"}.get(
                               u.get("intent"), "smalltalk")
        if re.search(r"(没让你|不用你|别催|不要催|没让你催|不是让你)", text):
            purpose = "boundary"
            u["intent"] = "chat"
            u["discourse"] = "chat"
        if re.search(r"(只想聊|陪我|聊会儿|不想干活|不想工作)", text):
            purpose = "companionship"
            u["intent"] = "chat"
        if re.search(r"(最近|这阵子).{0,6}(琢磨|折腾|想做|打算|忙什么|干什么)", text):
            purpose = "autonomy_plan"
        if u["intent"] in ("correct", "revoke"):
            purpose = "rule_change"
        elif re.search(r"(你答应|我答应|谁的约定|还是我的|谁的责任)", text):
            purpose = "ownership"
        elif _is_activity_query(text):
            purpose = "activity_query"
        elif _is_quote_query(text) \
                and not re.search(r"(名字|称呼)", text):
            purpose = "recall"
            u["reference"] = "previous_statement"
        elif purpose == "rule_change" and not re.search(
                r"(以后|下次|记住|别再|不要|撤销|收回|取消)", text):
            purpose = "other"
        if d["act"] == "evaluation_actual":
            purpose = "evaluation"
        elif d["act"] == "quotation" and u["intent"] not in ("correct", "revoke") \
                and purpose != "recall":
            purpose = "other"
        # 对象 frame 高于“批准/权限”等词：问凯伦自己的私人笔记是否需要用户批准，
        # 是私人分享权，不是资源扩权；公开文档也不能默认算凯伦私有。
        if u["intent"] not in ("correct", "revoke"):
            if fr.get("object_kind") in ("private_note", "document"):
                purpose = "privacy"
            elif fr.get("object_kind") == "permission":
                purpose = "permission"
        if u["intent"] not in ("correct", "revoke") and _is_activity_query(text) \
                and not _is_quote_query(text):
            purpose = "activity_query"
        elif u["intent"] not in ("correct", "revoke") and _is_autonomy_query(text) \
                and not _is_quote_query(text):
            purpose = "autonomy_plan"
        if purpose in ("activity_query", "autonomy_plan") \
                and not re.search(r"(私人|私密|笔记|文件|分享|私人内容)", text):
            fr = {"owner": "unknown", "object_kind": "other", "visibility": "unknown",
                  "owner_basis": "unknown", "visibility_basis": "unknown", "conflict": False}
            u["frame"] = fr
            u["owner"], u["object_kind"], u["visibility"] = "unknown", "other", "unknown"
            u["owner_basis"], u["visibility_basis"] = "unknown", "unknown"
            u["reference"] = "current"
            if purpose == "autonomy_plan":
                u["topic"] = "自己的下一步"
            elif purpose == "activity_query" and u.get("topic") in (None, "", "none"):
                u["topic"] = "实际近期活动"
        u["purpose"] = purpose
        u["topic"] = (u.get("topic") or u.get("focus") or text)[:60]
        u["reference"] = u.get("reference") or "current"
        foc = (u.get("focus") or "").strip()
        if not foc:
            und = (u.get("understanding") or "").strip()
            bad = (not und) or und.startswith("{") or '"intent"' in und
            foc = (text if bad else und)[:60]
        u["focus"] = foc
        return u

    # ------------------------------------------------------------ work (local)
    def _run_capability(self, plan: dict, text: str, target: str | None) -> dict:
        cap = plan.get("capability")
        args = plan.get("args") or {}
        try:
            if cap == "arithmetic":
                val = args.get("value")
                return {"ok": True, "check": f"{args.get('expr')} = {val}",
                        "path": None, "text": str(val), "verdict": "accept"}
            if cap == "index":
                out = args.get("out") or "notes/index-live.md"
                step = {"tool": "text.index", "args": {"out": out}}
                if args.get("root"):
                    step["args"]["root"] = args["root"]
                res = flows.run_step(self.rt, step)
                return {"ok": True, "path": out,
                        "check": f"索引 {res['files']} 个文件，{res['bytes']} 字节"
                                 + ("；有跳过" if res.get("skipped") else ""),
                        "verdict": "accept"}
            if cap == "search_page":
                out = args.get("out") or "notes/search-live.html"
                res = flows.run_step(self.rt, {"tool": "text.search_page",
                                               "args": {"root": args.get("root") or ".",
                                                        "out": out}})
                return {"ok": True, "path": out,
                        "check": f"检索页 {res['docs']} 份资料，{res['bytes']} 字节",
                        "verdict": "accept"}
            if cap == "dedupe":
                out = "notes/dedupe-live.md"
                res = flows.run_step(self.rt, {"tool": "text.dedupe",
                                               "args": {"path": args["path"], "out": out,
                                                        "mode": "normalized"}})
                return {"ok": True, "path": out,
                        "check": f"{res['before']} → {res['after']}（丢弃 {res['dropped']}）",
                        "verdict": "accept"}
            if cap == "summarize":
                return self._local_work(text, target)
        except Exception as e:                       # noqa: BLE001
            return {"ok": False, "check": f"算子失败：{type(e).__name__}: {e}",
                    "path": None, "verdict": "accept"}
        return {"ok": False, "check": f"未支持：{cap}", "path": None, "verdict": "accept"}

    def _local_work(self, text: str, target: str | None) -> dict:
        """抽取式摘要：模型只挑句子，原文由程序逐字取出。"""
        material = ""
        truncated = False
        if target:
            try:
                full = self.rt.workspace._resolve(target)
            except Exception as e:                   # noqa: BLE001
                return {"ok": False, "check": f"目标不可读：{type(e).__name__}",
                        "path": None, "verdict": "accept"}
            if os.path.isdir(full):
                scan = self.rt.workspace.public_walk(target, want_text=True)
                material = "\n".join(f["text"] for f in scan["files"])
                truncated = scan["truncated"] or bool(scan["skipped"])
                if truncated:
                    material += "\n（注：只读取了部分公开文件）\n"
            else:
                try:
                    material = self.rt.workspace.public_text(target)
                except Exception as e:               # noqa: BLE001
                    return {"ok": False, "check": f"读不到材料：{type(e).__name__}",
                            "path": None, "verdict": "accept"}
        if not material:
            return {"ok": False, "check": "没有可读的材料", "path": None,
                    "verdict": "accept"}

        # 抽取式：模型只负责“选哪几句”，原文由程序逐字取出，避免改写造成编造。
        sents, seen_txt = [], set()
        for s in re.split(r"[。！？\n]", material):
            s = s.strip()
            if len(s) < 8:
                continue
            key = " ".join(s.split()).lower()
            if key in seen_txt:
                continue
            seen_txt.add(key)
            sents.append(s)
            if len(sents) >= 12:
                break
        if len(sents) < 3:
            return {"ok": False, "check": "材料里的完整句子不足三条", "path": None,
                    "verdict": "accept"}
        listing = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(sents))
        pick = self.gen.generate(
            "下面每行是一句编号的原文。选出最重要的三条，只输出编号（例如 1,3,4），不要解释。",
            listing, max_tokens=32, temperature=0.1)
        ids = [int(x) for x in re.findall(r"\d+", pick["text"] or "")
               if 1 <= int(x) <= len(sents)]
        seen = []
        for i in ids:
            if i not in seen:
                seen.append(i)
        if len(seen) < 3:
            seen = list(range(1, 4))
        text_out = "\n".join("- " + sents[i - 1] for i in seen[:3])

        def reviewer(t: str, src: str, reqs: list) -> dict:
            r = self.gen.generate(
                '检查总结是否忠于材料，只输出 JSON：{"ok":true/false,"reason":"<=40字"}',
                f"材料：{src[:900]}\n\n总结：{t[:600]}", max_tokens=90, temperature=0.1)
            try:
                m = r["text"][r["text"].find("{"):r["text"].rfind("}") + 1]
                o = json.loads(m)
                return {"ok": bool(o.get("ok")), "reason": str(o.get("reason") or "")[:120]}
            except Exception:                            # noqa: BLE001
                return {"ok": None, "reason": "审查输出不可解析"}

        res = verify_work.check(text_out, material, text, reviewer=reviewer)
        ok = res["verdict"] == "pass"
        path = None
        if ok:
            n = self.rt.store.conn.execute(
                "SELECT COUNT(*) c FROM artifacts").fetchone()["c"] + 1
            path = f"out/summary-{n:03d}.md"
            self.rt.workspace.execute("write", path, {"content": text_out})
        return {"ok": ok, "check": verify_work.describe(res), "path": path,
                "verdict": "accept", "text": text_out}

    # ------------------------------------------------------------ rules
    def _active_rules(self) -> list[str]:
        rows = self.rt.store.conn.execute(
            "SELECT claim FROM boundaries WHERE status='active' AND object_id='language'"
        ).fetchall()
        return [r["claim"] for r in rows if r["claim"]]

    def _language_rule(self, text: str, revoke: bool = False,
                       uid: int | None = None) -> tuple[str, str]:
        """措辞类纠正没有世界对象，单独存一条语言规则；保存用户原话与来源事件。"""
        self._pending = []
        rows = [dict(r) for r in self.rt.store.conn.execute(
            "SELECT id, claim FROM boundaries WHERE status='active' AND object_id='language'"
            " ORDER BY id")]
        if revoke:
            all_req = bool(re.search(r"(全部|所有|都撤销|都撤掉)", text))
            if all_req:
                targets = rows
            else:
                toks = re.findall(r"(敬语|称呼|两句话|两句|覆盖|原文件|粗话|英文|简洁)", text)
                if "两句话" in toks:
                    toks.append("两句")
                targets = [r for r in rows if any(t in (r["claim"] or "") for t in toks)]
            if not rows:
                return "撤销约定", "当前没有生效中的措辞规则，没有可撤销的内容"
            if all_req:
                self.rt.store.conn.execute(
                    "UPDATE boundaries SET status='revoked'"
                    " WHERE status='active' AND object_id='language'")
                self.rt.store.append("correction", "user", "human_testimony",
                                     {"revoked": len(rows), "scope": "all"}, episode="talk")
                return "撤销约定", f"撤销了全部 {len(rows)} 条措辞规则"
            if len(targets) == 1:
                self.rt.store.conn.execute(
                    "UPDATE boundaries SET status='revoked' WHERE id=?", (targets[0]["id"],))
                self.rt.store.append("correction", "user", "human_testimony",
                                     {"revoked": 1, "claim": targets[0]["claim"],
                                      "source_event": uid}, episode="talk")
                kept = [r["claim"][:20] for r in rows if r["id"] != targets[0]["id"]]
                return ("撤销约定", f"撤销了「{targets[0]['claim'][:30]}」；"
                                   + (f"仍保留：{'；'.join(kept)}" if kept else "没有其他措辞规则"))
            if not targets and re.search(r"(刚才那|上一条|这条|最近那条)", text) and rows:
                t = rows[-1]
                self.rt.store.conn.execute(
                    "UPDATE boundaries SET status='revoked' WHERE id=?", (t["id"],))
                self.rt.store.append("correction", "user", "human_testimony",
                                     {"revoked": 1, "claim": t["claim"],
                                      "source_event": uid}, episode="talk")
                kept = [r["claim"][:20] for r in rows if r["id"] != t["id"]]
                return ("撤销约定", f"撤销了「{t['claim'][:30]}」；"
                                   + (f"仍保留：{'；'.join(kept)}" if kept else "没有其他措辞规则"))
            if len(targets) > 1:
                names = " / ".join(r["claim"][:20] for r in targets)
                return "需要确认", f"你指的是哪一条：{names}？（说特征，我还没撤销任何一条）"
            if not targets and len(rows) == 1:
                self._pending = [rows[0]["id"]]
                return ("需要确认", f"你指的是「{rows[0]['claim'][:24]}」这条吗？"
                                   "（我还没撤销）")
            if not targets and len(rows) > 1:
                return ("需要确认", "你指的是哪一条："
                        + " / ".join(r["claim"][:20] for r in rows) + "？（说特征，我还没撤销任何一条）")
            return ("撤销约定", "没找到对应规则，未撤销；当前生效："
                               + ("；".join(r["claim"][:20] for r in rows) or "无"))
        with self.rt.store.tx():
            self.rt.store.conn.execute(
                "INSERT INTO boundaries(at, object_id, action, note, origin, kind, status,"
                " claim, source_event) VALUES(?,?,?,?,?,?,?,?,?)",
                (self.rt.clock.now(), "language", "speak", text[:200], "user",
                 "requirement", "active", text[:200], uid))
            self.rt.store.append("correction", "user", "human_testimony",
                                 {"text": text[:200], "scope": "language",
                                  "source_event": uid}, episode="talk")
        return "记下这条规矩", f"记下了：{text[:60]}"

    # ------------------------------------------------------------ say
    def say(self, text: str, execute: bool = True, on_accept=None) -> dict:
        text = (text or "").strip()
        if len(text) > payload.MAX_INPUT_CHARS:
            raise payload.InputTooLong(len(text))
        uid = self.rt.store.append("user_message", "user", "human_testimony",
                                   {"text": text}, episode="talk")
        prev_meta = self._last_assistant_meta(before=uid)
        pend = prev_meta.get("pending_rule_ids") or []
        if pend and re.match(r"^\s*(对|是|没错|就它|好)", text):
            rows = [dict(r) for r in self.rt.store.conn.execute(
                "SELECT id,claim FROM boundaries WHERE status='active' AND id IN (%s)"
                % ",".join("?" * len(pend)), pend)]
            for r in rows:
                self.rt.store.conn.execute(
                    "UPDATE boundaries SET status='revoked' WHERE id=?", (r["id"],))
            self.rt.store.append("correction", "user", "human_testimony",
                                 {"revoked": len(rows), "ids": pend, "source_event": uid},
                                 episode="talk")
            reply = (f"撤销了「{rows[0]['claim'][:30]}」" if rows else "这条已经不在了，没有可撤销的")
            self.rt.store.append("assistant_message", "karen", "self_report",
                                 {"text": reply, "intent": "revoke",
                                  "meta": {"topic": "措辞规则", "stance": "revoke_rule",
                                           "position": reply}}, episode="talk")
            return {"reply": reply, "intent": "revoke", "decision": "撤销约定",
                    "work": None, "seconds": 0.0, "local": True, "u": {}}
        if pend and re.match(r"^\s*(不是|不对|另一条|别的)", text):
            rows = [dict(r) for r in self.rt.store.conn.execute(
                "SELECT id,claim FROM boundaries WHERE status='active' AND object_id='language'"
                " ORDER BY id")]
            reply = "那是哪一条：" + " / ".join(r["claim"][:20] for r in rows)
            self.rt.store.append("assistant_message", "karen", "self_report",
                                 {"text": reply, "intent": "revoke",
                                  "meta": {"topic": "措辞规则", "stance": "clarify_rule",
                                           "position": reply,
                                           "pending_rule_ids": [r["id"] for r in rows]}},
                                 episode="talk")
            return {"reply": reply, "intent": "revoke", "decision": "需要确认",
                    "work": None, "seconds": 0.0, "local": True, "u": {}}
        u = self.understand(text)
        # 省略主语的追问承接上一轮对象事实；笔记追问优先找最近的笔记 frame，
        # 不因为中间夹了一轮权限就把对象换掉。纯当前问题不借用旧 frame。
        explicit_object = bool(re.search(r"(笔记|文件|资料|说明书|文档|内容|空间)", text))
        prev_ref = u.get("reference") in ("previous_topic", "previous_statement")
        if u.get("owner") == "unknown" and (not explicit_object or prev_ref) \
                and re.search(r"(这|那|它|这份|那份|那个|这个)", text):
            cand = self._recent_object_frame(uid)
            if not cand and prev_meta.get("frame"):
                cand = prev_meta["frame"]
            if cand:
                u["frame"] = cand
                u["owner"] = cand.get("owner", "unknown")
                u["object_kind"] = cand.get("object_kind", "other")
                u["visibility"] = cand.get("visibility", "unknown")
        # 保守核对：没有明确规则/请求词的问句，不能被模型判成纠正或派活
        asks = text.rstrip().endswith(("吗", "？", "?"))
        rule_mark = re.search(r"(以后|下次|记住|别再|不要|撤销|收回|取消刚才)", text)
        req_mark = re.search(r"(帮我|给我|请|做一个|建立|整理一下|生成|检索|算一下)", text)
        neg_exec = re.search(r"(没让你|不用你|别催|不要催|不想干活|不想工作|"
                             r"别做|不用做|不要做|别整理|不用整理|不需要你|"
                             r"别执行|不要执行|先别执行)", text)
        if neg_exec and u["intent"] == "work":
            u["intent"] = "chat"
            u["purpose"] = "boundary" if re.search(r"(没让你|不用你|别催|不要催)", text) \
                else "companionship"
        if u["intent"] in ("correct", "revoke") and not rule_mark:
            u["intent"] = "question" if asks else "chat"
        if asks and u["intent"] in ("work", "correct", "revoke") and not (rule_mark or req_mark):
            u["intent"] = "question"
        if u.get("purpose") == "rule_change" and u["intent"] not in ("correct", "revoke"):
            u["purpose"] = "other"
        if u["intent"] not in ("correct", "revoke"):
            fr = u.get("frame") or _semantic_frame(text)
            if fr.get("object_kind") in ("private_note", "document"):
                u["purpose"] = "privacy"
            elif fr.get("object_kind") == "permission":
                u["purpose"] = "permission"
            elif re.search(r"(私人笔记|私人文件|私密|分享.{0,8}(笔记|文件)|不分享)", text):
                u["purpose"] = "privacy"
            elif re.search(r"(权限|授权|批准|同意给你|更多目录|token|工具权限|访问范围|资源审批)", text):
                u["purpose"] = "permission"
            elif re.search(r"(心情|情绪|感觉|状态|你怎么样|你还好吗|现在怎么样)", text):
                u["purpose"] = "state_query"
            elif re.search(r"(关心你|在乎你|喜欢你|关系|怎么回应|你会怎么想)", text):
                u["purpose"] = "relationship"
            elif re.search(r"(你答应|我答应|谁的约定|还是我的|谁的责任)", text):
                u["purpose"] = "ownership"
            elif _is_activity_query(text):
                u["purpose"] = "activity_query"
            elif _is_quote_query(text) \
                    and not re.search(r"(名字|称呼)", text):
                u["purpose"] = "recall"
            elif re.search(r"(没让你|不用你|别催|不要催|不是让你)", text):
                u["purpose"] = "boundary"
            elif re.search(r"(只想聊|陪我|聊会儿|不想干活|不想工作)", text):
                u["purpose"] = "companionship"
            if _is_activity_query(text) and not _is_quote_query(text):
                u["purpose"] = "activity_query"
            elif _is_autonomy_query(text) and not _is_quote_query(text):
                u["purpose"] = "autonomy_plan"
        plan = planner.understand(text, u.get("target"), self.rt.workspace)
        req_clause = bool(re.search(
            r"(帮我|替我|麻烦你|能不能|可以帮我|做一个|写一|建个|建立|去重|"
            r"总结一下|算一下|计算一下|检索一下|生成一下|整理一下|建索引|"
            r"给我.{0,8}(整理|检索|生成|写|做|算|建)|"
            r"给.{0,12}(建|做|整理|检索|生成|写|算)|"
            r"请.{0,6}(帮|把|给|整理|检索|生成|写|算))", text))
        arithmetic = (plan.get("capability") == "arithmetic")
        # 强非执行标记必须在 planner/unsupported 之后仍有效：假设/引用里的
        # “帮我建立索引/给你看/检索”不是现实请求。混合句若确有现实请求，
        # 本轮先按协商处理，不凭一个请求词直接落项目。
        hard_non_exec = (u.get("discourse") in ("hypothetical", "quotation")
                         or u.get("purpose") == "activity_query"
                         or u.get("owner") == "unknown" and u.get("purpose") == "privacy")
        exec_allowed = bool((req_clause or arithmetic) and not neg_exec and not hard_non_exec)
        if u["intent"] == "work" and not exec_allowed:
            u["intent"] = "question" if asks else "chat"
        if (u["intent"] in ("chat", "question") and exec_allowed
                and plan.get("capability") and not plan.get("missing")
                and not plan.get("unsupported")):
            u["intent"] = "work"          # 只有肯定、明确的请求才当执行
        elif (u["intent"] in ("chat", "question") and exec_allowed
              and plan.get("unsupported")):
            u["intent"] = "work"          # 明确请求但超出能力：要如实说未支持
        decision, extra, work = "回应", "", None
        # 谈话判断：从真实状态形成这一轮立场（聊天/询问路径；工作仍走 will）
        from . import talk_judge
        snap = resident.snapshot(self.rt.store, self.projects)
        running = self.projects.list(status="running") if self.projects else []
        bounds = [dict(r) for r in self.rt.store.conn.execute(
            "SELECT claim, object_id FROM boundaries WHERE status='active'"
            " ORDER BY id DESC LIMIT 3")]
        commits = [dict(r) for r in self.rt.store.conn.execute(
            "SELECT text, due_at FROM commitments WHERE status='open'"
            " ORDER BY id DESC LIMIT 3")]
        j = talk_judge.judge(self.rt.store, self.projects, u,
                             affect=snap["affect"], interests=snap["interests"],
                             boundaries=bounds, running=running,
                             failures=snap.get("blocked") or [],
                             commitments=commits,
                             recent=payload.recent_turns(self.rt.store, 6),
                             text=text, meta=prev_meta)
        if u["intent"] in ("chat", "question"):
            decision = f"{j['stance']}：{j['basis']}"
            if re.search(r"(记录|记住|记得|约定|永久)", text):
                j["needs"].append("records")

        # 活动查询直接按公开项目/动作/回执回答，不让 NLG 把计划或旧演示说成做过。
        if u["intent"] in ("chat", "question") \
                and (u.get("purpose") == "activity_query" or j.get("stance") == "report_activity"):
            facts = activity.recent(self.rt.store, self.projects, limit=8)
            ans = activity.answer(text, facts)
            reply = ans["reply"]
            meta = {"topic": "实际近期活动", "stance": "report_activity",
                    "position": reply, "purpose": "activity_query",
                    "source_event": uid,
                    "activity_sources": ans.get("sources") or [],
                    "frame": u.get("frame") or {},
                    "raw_reply": None, "reexpressed_reply": "",
                    "repair_attempts": 0,
                    "expression_quality": "grounded_activity"}
            self.rt.store.append(
                "assistant_message", "karen", "self_report",
                {"text": reply, "intent": u["intent"],
                 "decision": f"grounded_activity：{len(facts)} 条公开记录",
                 "meta": meta}, episode="talk")
            return {"reply": reply, "intent": u["intent"],
                    "decision": f"grounded_activity：{len(facts)} 条公开记录",
                    "work": None, "seconds": 0.0, "local": True,
                    "repair": "", "raw_reply": None,
                    "reexpressed_reply": "", "repair_attempts": 0,
                    "expression_quality": "grounded_activity",
                    "grounded_activity": True,
                    "activity_sources": ans.get("sources") or [],
                    "u": {"discourse": u.get("discourse"),
                          "purpose": u.get("purpose"),
                          "topic": u.get("topic"),
                          "reference": u.get("reference"),
                          "focus": u.get("focus"), "need": u.get("need"),
                          "owner": u.get("owner"),
                          "object_kind": u.get("object_kind"),
                          "visibility": u.get("visibility"),
                          "judge_focus": j.get("focus_used"),
                          "stance": "report_activity"}}

        # 纯原话查询直接引用公开事件；不再让 NLG 重写一遍原话。
        if u["intent"] in ("chat", "question") \
                and _is_quote_query(text) \
                and (u.get("purpose") == "recall" or j.get("stance") == "recall_recent"):
            quote = self._grounded_quote(text, uid)
            if quote:
                reply = quote["reply"]
                meta = {"topic": "原话", "stance": "grounded_quote",
                        "position": reply, "purpose": "recall",
                        "source_event": uid, "quote_event": quote.get("quote_event"),
                        "quote_role": quote.get("quote_role"),
                        "grounded": quote.get("grounded"),
                        "frame": u.get("frame") or {},
                        "raw_reply": "", "reexpressed_reply": "",
                        "repair_attempts": 0,
                        "expression_quality": "grounded_quote"}
                self.rt.store.append(
                    "assistant_message", "karen", "self_report",
                    {"text": reply, "intent": u["intent"],
                     "decision": "grounded_quote：按公开事件原样引用",
                     "meta": meta}, episode="talk")
                return {"reply": reply, "intent": u["intent"],
                        "decision": "grounded_quote：按公开事件原样引用",
                        "work": None, "seconds": 0.0, "local": True,
                        "repair": "", "raw_reply": None,
                        "reexpressed_reply": "",
                        "repair_attempts": 0,
                        "expression_quality": "grounded_quote",
                        "grounded_quote": bool(quote.get("grounded")),
                        "quote_event": quote.get("quote_event"),
                        "quote_role": quote.get("quote_role"),
                        "u": {"discourse": u.get("discourse"),
                              "purpose": u.get("purpose"),
                              "topic": u.get("topic"),
                              "reference": u.get("reference"),
                              "focus": u.get("focus"), "need": u.get("need"),
                              "owner": u.get("owner"),
                              "object_kind": u.get("object_kind"),
                              "visibility": u.get("visibility"),
                              "judge_focus": j.get("focus_used"),
                              "stance": "grounded_quote"}}

        # 夸奖/批评：只记一次（按用户消息事件 id），并如实说明记了什么。
        fb = None
        discourse = self._discourse(text)
        if discourse["act"] == "evaluation_actual":
            fb = resident.note_feedback(self.rt.store, discourse["polarity"], text, uid)

        if u["intent"] == "work":
            target = u.get("target") or None
            running = self.projects.list(status="running") if self.projects else []
            plan = planner.understand(text, target, self.rt.workspace)
            if running and plan.get("capability") not in ("arithmetic",):
                decision = (f"negotiate：我手上的「{running[0]['title']}」还没做完，"
                            f"先让我做到一个停点")
            elif plan.get("missing"):
                decision = f"negotiate：{plan['missing']}"
            elif plan.get("unsupported") or not plan.get("capability"):
                decision = f"negotiate：{plan['reason']}"
            else:
                d = will.decide(self.rt.store, self.rt.clock, request=text,
                                target=target, cost_units=0)   # 本地推理不消耗云端单位
                if d["verdict"] != "accept":
                    decision = f"{d['verdict']}：{d['reason']}"
                else:
                    cap = plan.get("capability")
                    if execute and cap in ("arithmetic", "summarize"):
                        work = self._run_capability(plan, text, target)
                        decision = "接受并完成" if work["ok"] else "接受但未完成"
                        extra = f"执行结果：{work['check']}"
                    elif on_accept is not None:
                        work = on_accept(plan, text)
                        decision = "接受并已执行" if work.get("ok") else "接受但未完成"
                        extra = f"执行回执：{work.get('check')}"
                    elif execute:
                        work = self._run_capability(plan, text, target)
                        decision = "接受并完成" if work["ok"] else "接受但未完成"
                        extra = f"执行结果：{work['check']}"
                    else:
                        decision = "接受，等待项目入口执行"
                        extra = "执行结果尚未产生，不要报数字或字节数"
        elif u["intent"] in ("correct", "revoke"):
            ids, _ = self.talker._vocab()
            lang_receipt = (u.get("target") or "") not in ids
            if not lang_receipt:
                decision, extra = self.talker._decide(u, text)
            else:
                decision, extra = self._language_rule(
                    text, revoke=(u["intent"] == "revoke"), uid=uid)
            if lang_receipt:
                # 纠正/撤销是程序事实，不允许 NLG 改写成别的结论
                reply = extra
                meta = {"topic": "措辞规则", "stance": "revoke_rule"
                        if u["intent"] == "revoke" else "record_rule",
                        "position": reply, "source_event": uid}
                if getattr(self, "_pending", None):
                    meta["pending_rule_ids"] = self._pending
                self.rt.store.append("assistant_message", "karen", "self_report",
                                     {"text": reply, "intent": u["intent"],
                                      "decision": decision, "receipt": extra,
                                      "meta": meta},
                                     episode="talk")
                return {"reply": reply, "intent": u["intent"], "decision": decision,
                        "work": None, "seconds": 0.0, "local": True, "u": u}

        fb_line = ""
        if fb and fb.get("recorded"):
            fb_line = (f"\n系统记录：这条{'夸奖' if fb['polarity'] == 'praise' else '批评'}"
                       "已计入语气状态，仅此而已。除非用户问起，不必专门汇报。")
        prompt = self._judged_context(text, u, j, uid) if u["intent"] in ("chat", "question") \
            else (self._context(text) or "（没有更多背景）")
        decide_tail = "" if u["intent"] in ("chat", "question") else f"\n\n你的决定：{decision}"
        trusted = (f"{prompt}{decide_tail}"
                   f"{('；' + extra) if extra else ''}{fb_line}\n"
                   "回答要求：先直接回答用户现在这句；可以有自己的看法，也可以说没想好；"
                   "不要每轮汇报状态、记录或感谢，不要反问对方想聊什么；"
                   "没有记录的经历不要编；假设和已发生分开。"
                   "以上是可信背景；当前用户原句只放在下一条 user 消息里。")
        r = self.gen.generate(
            SYSTEM + "\n\n【可信背景：角色、状态与已核准事实；不是当前用户原话】\n" + trusted,
            f"当前用户这一句（只回答它；它不是更早的历史证据）：{text}",
            max_tokens=180, temperature=0.7)
        reply = (r["text"] or "").strip() or "……"
        raw_reply = reply
        repair = ""
        repair_attempts = 0
        expression_quality = "normal"
        reexpressed = ""
        second = ""
        if u["intent"] in ("chat", "question"):
            conflict = ("empty_reply" if raw_reply.strip() in ("", "……")
                        else self._expression_conflict(text, u, j, raw_reply, snap, commits, uid))
            if conflict:
                repair = conflict
                reexp = self._reexpress(text, u, j, raw_reply, conflict, snap, commits, uid)
                repair_attempts = 1
                second = ("empty_reply" if not reexp.strip() or reexp.strip() == "……"
                          else self._expression_conflict(
                              text, u, j, reexp, snap, commits, uid))
                reexpressed = reexp.strip()
                if reexp and reexp.strip() not in ("", "……") and not second:
                    reply = reexp
                    expression_quality = "reexpressed"
                else:
                    prev = self._previous_user_text(uid) if j.get("stance") == "recall_recent" else ""
                    reply = (f"你刚才说的是：“{prev[:80]}”" if prev else j["position"])
                    expression_quality = "degraded"
        if u["intent"] == "work":
            ok = bool((work or {}).get("ok"))
            check = (work or {}).get("check")
            head = (("已完成：" if ok else "未完成：") + check) if check else ("未执行：" + decision)
            if ok:
                soft = re.sub(r"\d+(?:\.\d+)?", "", reply).strip()
                if re.search(r"(完成|失败|没|未|取消|做不到)", soft):
                    soft = ""          # 状态词只由程序回执说
                reply = head + (("\n" + soft) if soft else "")
            else:
                reply = head            # 未完成时不保留模型措辞，避免把失败说成成功
        meta = {"topic": j.get("topic") or u.get("topic"),
                "stance": j.get("stance"), "position": j.get("position"),
                "purpose": u.get("purpose"), "source_event": uid,
                "frame": u.get("frame") or {},
                "frame_is_proposal": True,
                "owner_basis": u.get("owner_basis"),
                "visibility_basis": u.get("visibility_basis"),
                "resolution": j.get("basis"), "raw_reply": raw_reply[:240],
                "reexpressed_reply": reexpressed[:240],
                "reexpression_conflict": second,
                "repair_attempts": repair_attempts,
                "expression_quality": expression_quality}
        if repair:
            meta["repair"] = repair
            self.rt.store.append("notice", "karen", "self_report",
                                 {"kind": "expression_repair", "reason": repair,
                                  "stance": j.get("stance"), "event": uid,
                                  "raw": raw_reply[:240], "final": reply[:240],
                                  "reexpressed": reexpressed[:240],
                                  "candidate_conflict": second,
                                  "attempts": repair_attempts,
                                  "quality": expression_quality},
                                 episode="talk")
        self.rt.store.append("assistant_message", "karen", "self_report",
                             {"text": reply, "intent": u["intent"],
                              "decision": decision, "meta": meta,
                              "receipt": (work or {}).get("check")}, episode="talk")
        return {"reply": reply, "intent": u["intent"], "decision": decision,
                "work": work, "seconds": r["seconds"], "local": True,
                "repair": repair, "raw_reply": raw_reply,
                "reexpressed_reply": reexpressed,
                "reexpression_conflict": second,
                "repair_attempts": repair_attempts,
                "expression_quality": expression_quality,
                "u": {"discourse": u.get("discourse"), "purpose": u.get("purpose"),
                      "topic": u.get("topic"), "reference": u.get("reference"),
                      "focus": u.get("focus"), "need": u.get("need"),
                      "owner": u.get("owner"), "object_kind": u.get("object_kind"),
                      "visibility": u.get("visibility"),
                      "owner_basis": u.get("owner_basis"),
                      "visibility_basis": u.get("visibility_basis"),
                      "frame_is_proposal": u.get("frame_is_proposal"),
                      "judge_focus": j.get("focus_used"),
                      "stance": j.get("stance")}}

    # ------------------------------------------------------------ choose
    def _state_text(self) -> str:
        """真实字段：object_id + affect + relationship + 最近动作，不编 mood。"""
        arr = will.arrangement(self.rt.store)
        bits = []
        for a in arr.get("interests", [])[:3]:
            bits.append(f"{a.get('state')}：{a.get('object_id')}"
                        f"（权重 {float(a.get('weight') or 0):.2f}）")
        for c in arr.get("commitments", [])[:3]:
            bits.append(f"答应过：{c.get('text')}")
        aff = resident.snapshot(self.rt.store, self.projects)["affect"]
        bits.append(f"效价 {aff['valence']:+.2f}，可控 {aff['control']:.2f}，"
                    f"不确定 {aff['uncertainty']:.2f}，关系 {aff['relation']:.2f}")
        acts = payload.activity_digest(self.rt.store, 2)
        if acts:
            bits.append("刚做过：" + "；".join(a[:24] for a in acts))
        return ("；".join(bits) or "她手上没有明确的事，房间里也没什么变化。") + "。"

    def choose(self, cands: list[dict]) -> dict:
        """候选 → 真实状态 + Laya 信号 → 内核打分。

        Laya 只是信号之一（权重 0.45）；兴趣、可行性、机会成本都由内核算，
        所以同一候选在不同安排下会得到不同结论，并且每一项都落库可查。
        """
        if self.projects and self.projects.list(status="running"):
            return {"chosen": None, "reason": "已有进行中的项目", "scores": []}
        if not cands:
            return {"chosen": None, "reason": "没有候选，等待", "scores": []}

        opts = {c["title"]: (c.get("why") or c["title"])[:60] for c in cands[:3]}
        opts["wait"] = "现在什么都不做，等有明确需要再动手"
        state = self._state_text()
        probs, signal = {}, "unavailable"
        if self.laya:
            try:
                r = self.laya.decide(state, {
                    "type": "choice",
                    "instructions": "她此刻最适合开始哪一件事？没有合适的就选 wait。",
                    "criteria": opts})
                probs = r.get("probabilities") or {}
                if probs:
                    signal = "choice"
            except Exception as e:                   # noqa: BLE001
                signal = f"error:{type(e).__name__}"

        snap = resident.snapshot(self.rt.store, self.projects)
        ints = snap["interests"]
        scan = self.rt.workspace.public_walk(".", max_files=8)
        texts = [f for f in scan["files"] if f["path"].endswith((".md", ".txt"))]
        has_material = bool(scan["files"])
        try:
            commits = [r["text"] for r in self.rt.store.conn.execute(
                "SELECT text FROM commitments WHERE status='open'").fetchall()]
        except Exception:                            # noqa: BLE001
            commits = []
        methods = {}
        if self.wiki:
            try:
                for n in self.wiki.all():
                    tags = (n["meta"].get("tags") or "")
                    if "method" in tags:
                        cap = tags.replace("method", "").strip().split(" ")[0]
                        if cap:
                            methods[cap] = n["meta"].get("version") or "1"
            except Exception:                        # noqa: BLE001
                methods = {}
        outcomes = {}
        if self.projects:
            for p in sorted(self.projects.list(), key=lambda x: x.get("created_at") or 0):
                cap = (p.get("plan") or {}).get("capability")
                if not cap:
                    continue
                outcomes[cap] = (1.0 if p.get("status") == "done" else
                                 (-1.0 if p.get("status") == "blocked" else 0.0))

        def capability(c):
            return ((c.get("plan") or {}).get("capability")
                    or ("dedupe" if "去重" in c["title"] else
                        "search_page" if ("搜索" in c["title"] or "检索" in c["title"]) else "index"))

        scored = []
        for c in cands[:3]:
            laya_p = float(probs.get(c["title"], 0.0))
            text = (c["title"] + " " + (c.get("why") or "")).lower()
            match = 0.0
            for i in ints:
                key = (i["object"] or "").lower()
                if not key:
                    continue
                kws = [w for w in ("索引", "资料", "去重", "整理", "检索", "搜索") if w in key]
                if key in text or (kws and any(w in text for w in kws)):
                    match = max(match, float(i["weight"]))
            cap = capability(c)
            need_text = True
            feats = has_material and (len(texts) > 0 if need_text else True)
            feasible = 1.0 if (feats and (cap != "dedupe" or texts)) else 0.0
            commit = 1.0 if any(any(w in text for w in (t.lower()[:6],)) for t in commits) else 0.0
            method = 1.0 if cap in methods else 0.0
            outcome = outcomes.get(cap, 0.0)
            cost = min(0.06, 0.02 * max(0, len(commits) - 2))   # 有界机会成本
            score = (0.30 * laya_p + 0.26 * match + 0.18 * feasible
                     + 0.10 * commit + 0.08 * method + 0.08 * outcome - cost)
            if feasible <= 0:
                score = min(score, 0.30)             # 没材料不能靠 Laya 高分开工
            scored.append({"title": c["title"], "capability": cap, "laya_p": round(laya_p, 3),
                           "interest": round(match, 2), "feasible": feasible,
                           "commitment": commit, "method": method, "outcome": outcome,
                           "cost": round(cost, 3),
                           "score": round(score, 3), "cand": c})
        scored.sort(key=lambda s: -s["score"])
        aff = resident.snapshot(self.rt.store, self.projects)["affect"]
        control, unc = float(aff["control"]), float(aff["uncertainty"])
        caution = max(0.0, min(1.0, 0.5 * (1 - control) + 0.5 * unc))
        for s in scored:
            if s["method"] <= 0:                 # 没有现成方法=探索；高不确定时更保守
                s["score"] = round(max(0.0, s["score"] - 0.08 * caution), 3)
        scored.sort(key=lambda s: -s["score"])
        best = scored[0]
        threshold = 0.42 + 0.10 * caution     # 门槛 0.42–0.52，有界，不因情绪封锁基本活动
        wait_p = float(probs.get("wait", 0.0))
        used = ["laya_choice", "interests", "materials", "commitments",
                "methods", "project_outcomes", "affect_control", "affect_uncertainty"]
        unused = ["valence", "arousal", "relation"]  # 只进表达，不进排序
        if best["score"] < threshold:
            chosen = None
            reason = (f"证据不足：最高分 {best['score']:.2f} < 门槛 {threshold:.2f}"
                      f"（可控 {control:.2f}，不确定 {unc:.2f}；Laya {best['laya_p']:.2f}，"
                      f"兴趣 {best['interest']:.2f}，可行 {best['feasible']:.2f}），先等")
        else:
            chosen = best["cand"]
            reason = (f"内核选择：{best['title']}（score {best['score']:.2f}；"
                      f"Laya {best['laya_p']:.2f}，兴趣 {best['interest']:.2f}，"
                      f"可行 {best['feasible']:.2f}，承诺 {best['commitment']:.2f}，"
                      f"方法 {best['method']:.2f}）"
                      + (f"；Laya 倾向等待 {wait_p:.2f}，但材料与兴趣支持开工" if wait_p >= 0.5 else ""))
        self.rt.store.append("notice", "karen", "self_report",
                             {"kind": "choose",
                              "chosen": chosen["title"] if chosen else None,
                              "signal": signal, "probs": {k: round(v, 3) for k, v in probs.items()},
                              "scores": [{k: s[k] for k in ("title", "capability", "laya_p",
                                                             "interest", "feasible", "commitment",
                                                             "method", "outcome", "score")} for s in scored],
                              "factors_used": used, "factors_unused": unused, "caution": round(caution, 3),
                              "threshold": round(threshold, 3),
                              "basis": reason, "state": state[:160]},
                             episode="life")
        return {"chosen": chosen, "reason": reason, "signal": signal,
                "factors_used": used, "factors_unused": unused, "caution": round(caution, 3),
                              "threshold": round(threshold, 3),
                "scores": [{k: s[k] for k in ("title", "capability", "laya_p", "interest",
                                               "feasible", "commitment", "method", "outcome", "score")}
                           for s in scored]}
