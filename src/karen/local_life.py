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

from . import flows, payload, planner, resident, verify_work, will
from .talk import Talker, _parse

SYSTEM = ("你是凯伦，在本机长期生活的一个对话对象。说话具体、简短、平常，不表演情绪，也不刻意讨好。"
          "只用给你的、可核对的事实；没有记录的经历不要编。可以不同意、说没想好、想换个话题，"
          "但仍要回答当前问题。")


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
            mood = "心情中性"
        return f"按机制记录：{mood}，{calm}，{control}，{unsure}。"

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

        hypo = bool(re.search(r"(如果|要是|假设|假如|会不会|会怎样|会怎么)", text))
        actual = bool(re.search(r"(刚才|真的|已经).*(骂|夸|发生|说过)", text))
        if hypo:
            parts.append("本轮是假设提问，不是已发生的事：不要把它记成反馈、边界或经历，"
                         "也不要假装已经发生。")
        if actual and "骂" in text:
            parts.append("事实核对：记录里没有发生过的辱骂；如果上一轮谈过，那只是假设讨论。")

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
            parts.append("真实兴趣/未解问题（可据此说想做或不想做）：\n"
                         + (ints or "目前没有维持中的兴趣；可以说暂时没打算。"))
        if "relationship" in tags:
            parts.append("关系事实：这是本机上的长期对话对象；没有可核对的线下共同经历，不要编造一起做过的事。"
                         "关心可以体现在记得对方说过的事、回应对方处境、在不越界的前提下陪着聊；"
                         "不要说“我不怎么关心你”“没有情感联系”，也不要把关心等同于让对方多干活。"
                         "回答关心时先回应对方此刻的处境或情绪，再决定要不要提具体帮助；"
                         "不要拿工具、资源、工作、活动范围当关心的例子，也不要说“帮助你”作为唯一方式。")
        rules = self._active_rules()
        if rules:
            parts.append("必须遵守的措辞规矩：\n" + "\n".join(f"- {r}" for r in rules[:3]))
        return "\n\n".join(parts)

    # ------------------------------------------------------------ intent
    def understand(self, text: str) -> dict:
        r = self.gen.generate(
            "把用户这句话拆成意图，只输出 JSON："
            '{"intent":"chat|work|correct|revoke|question","target":"",'
            '"action":"","claim":"","temporary":false,"understanding":"一句话"}',
            f"用户说：{text}", max_tokens=140, temperature=0.2)
        u = _parse(r["text"])
        if not u.get("valid"):
            u = {"valid": True, "intent": "chat", "target": None, "action": None,
                 "claim": "", "temporary": False,
                 "understanding": (r["text"] or "")[:60]}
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

    def _language_rule(self, text: str, revoke: bool = False) -> tuple[str, str]:
        """措辞类纠正没有世界对象，单独存一条语言规则；重启后仍生效。"""
        if revoke:
            n = self.rt.store.conn.execute(
                "UPDATE boundaries SET status='revoked'"
                " WHERE status='active' AND object_id='language'").rowcount
            self.rt.store.append("correction", "user", "human_testimony",
                                 {"revoked": n, "scope": "language"}, episode="talk")
            return "撤销约定", (f"撤销了 {n} 条措辞规则" if n else "没有生效中的措辞规则")
        with self.rt.store.tx():
            self.rt.store.conn.execute(
                "INSERT INTO boundaries(at, object_id, action, note, origin, kind, status, claim)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (self.rt.clock.now(), "language", "speak", text[:200], "user",
                 "requirement", "active", text[:200]))
            self.rt.store.append("correction", "user", "human_testimony",
                                 {"text": text[:200], "scope": "language"}, episode="talk")
        return "记下这条规矩", f"以后按「{text[:40]}」来说"

    # ------------------------------------------------------------ say
    def say(self, text: str, execute: bool = True, on_accept=None) -> dict:
        text = text.strip()[:400]
        uid = self.rt.store.append("user_message", "user", "human_testimony",
                                   {"text": text}, episode="talk")
        u = self.understand(text)
        plan = planner.understand(text, u.get("target"), self.rt.workspace)
        imperative = bool(re.search(r"(帮我|给我|请|写一|做一个|建立|建个|整理一下|去重|"
                                    r"生成|总结一下|计算|算一下|检索|建索引)", text))
        if (u["intent"] in ("chat", "question") and plan.get("capability")
                and not plan.get("missing") and not plan.get("unsupported")
                and (imperative or plan.get("capability") == "arithmetic")):
            u["intent"] = "work"          # 只有明确请求才当执行，提问本身不动手
        elif (u["intent"] in ("chat", "question") and plan.get("unsupported")
              and re.search(r"(帮我|给我|请|写一|做一个|能不能|可以帮我|替我)", text)):
            u["intent"] = "work"          # 明确请求但超出能力：要如实说未支持
        decision, extra, work = "回应", "", None

        # 夸奖/批评：只记一次（按用户消息事件 id），并如实说明记了什么。
        fb = None
        hypothetical = bool(re.search(r"(如果|要是|假设|假如|会不会|会怎样|会怎么)", text))
        praise = re.search(r"(很棒|真棒|厉害|做得好|谢谢|喜欢你|真不错|不错)", text)
        negated = re.search(r"(不棒|不厉害|不怎么样|没帮上|不用谢|不是很好|不满意)", text)
        if praise and not negated and not hypothetical:
            fb = resident.note_feedback(self.rt.store, "praise", text, uid)
        elif re.search(r"(很烂|垃圾|没用|讨厌你|太差了|失望)", text) and not hypothetical:
            fb = resident.note_feedback(self.rt.store, "criticism", text, uid)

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
            if (u.get("target") or "") in ids:
                decision, extra = self.talker._decide(u, text)
            else:
                decision, extra = self._language_rule(
                    u.get("claim") or text, revoke=(u["intent"] == "revoke"))

        fb_line = ""
        if fb and fb.get("recorded"):
            fb_line = (f"\n系统记录：这条{'夸奖' if fb['polarity'] == 'praise' else '批评'}"
                       "已计入语气状态，仅此而已。除非用户问起，不必专门汇报。")
        prompt = self._context(text) or "（没有更多背景）"
        r = self.gen.generate(
            SYSTEM,
            f"{prompt}\n\n用户刚才说：{text}\n\n你的决定：{decision}"
            f"{('；' + extra) if extra else ''}{fb_line}\n"
            "回答要求：先直接回答用户现在这句，贴住话题；不要复述上一轮的答案，不要每轮汇报状态、感谢、记录或工作进度；"
            "如果用户追问“为什么”，接着解释你刚才那个看法；没有更深理由就说还没想清楚，不要反问澄清。"
            "假设问题按假设回答；被问“会不会不高兴”可以说会、看情况或提醒对方，不必说绝对不介意。"
            "没有记录的经历（身体、过去拥有的物品）不要说自己有过；假设和已发生要分开；"
            "可以不同意、说没想好或换话题；只有这轮确实新增了边界/承诺/计划，才简短说明记了什么。",
            max_tokens=180, temperature=0.7)
        reply = (r["text"] or "").strip() or "……"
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
        self.rt.store.append("assistant_message", "karen", "self_report",
                             {"text": reply, "intent": u["intent"],
                              "decision": decision,
                              "receipt": (work or {}).get("check")}, episode="talk")
        return {"reply": reply, "intent": u["intent"], "decision": decision,
                "work": work, "seconds": r["seconds"], "local": True}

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
