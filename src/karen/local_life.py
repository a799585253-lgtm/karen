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

SYSTEM = ("你是凯伦，住在一间小房间里。说话具体、简短，不夸张。"
          "只用给你的事实；没有记录的事不要编。不确定就说不确定。")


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
    def _context(self, text: str) -> str:
        turns = payload.recent_turns(self.rt.store, 6)
        hist = "\n".join(f"{'用户' if t['role'] == 'user' else '凯伦'}：{t['text']}"
                         for t in turns)
        ctx = self.wiki.context(text, k=2, max_chars=400)
        acts = payload.activity_digest(self.rt.store, 3)
        rules = self._active_rules()
        state = resident.digest_text(resident.snapshot(self.rt.store, self.projects))
        parts = ["你现在能从表里读到的状态（不是猜测）：\n" + state]
        if rules:
            parts.append("你必须遵守的措辞规矩：\n" + "\n".join(f"- {r}" for r in rules[:4]))
        if hist:
            parts.append("最近对话：\n" + hist)
        if acts:
            parts.append("你最近做过：\n" + "\n".join(acts))
        if ctx:
            parts.append("你记下的相关条目：\n" + ctx)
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
        elif re.search(r"(记住|以后[^。]{0,12}(不要|别|改说|叫|说))", text):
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
                res = flows.run_step(self.rt, {"tool": "text.index", "args": {"out": out}})
                return {"ok": True, "path": out,
                        "check": f"索引 {res['files']} 个文件，{res['bytes']} 字节"
                                 + ("；有跳过" if res.get("skipped") else ""),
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
    def say(self, text: str) -> dict:
        text = text.strip()[:400]
        uid = self.rt.store.append("user_message", "user", "human_testimony",
                                   {"text": text}, episode="talk")
        u = self.understand(text)
        plan = planner.understand(text, u.get("target"), self.rt.workspace)
        if (u["intent"] in ("chat", "question") and plan.get("capability")
                and not plan.get("missing") and not plan.get("unsupported")):
            u["intent"] = "work"          # 能真的做的请求，不会因为模型分类成闲聊就丢掉
        elif (u["intent"] in ("chat", "question") and plan.get("unsupported")
              and re.search(r"(帮我|给我|请|写一|做一个|能不能|可以帮我|替我)", text)):
            u["intent"] = "work"          # 明确请求但超出能力：要如实说未支持
        decision, extra, work = "回应", "", None

        # 夸奖/批评：只记一次（按用户消息事件 id），并如实说明记了什么。
        fb = None
        if re.search(r"(很棒|真棒|厉害|做得好|谢谢|喜欢你|真不错|不错)", text):
            fb = resident.note_feedback(self.rt.store, "praise", text, uid)
        elif re.search(r"(很烂|垃圾|没用|讨厌你|太差了|失望)", text):
            fb = resident.note_feedback(self.rt.store, "criticism", text, uid)
        if fb and fb.get("recorded"):
            u["intent"] = "chat"          # 夸奖/批评只记账，不顺手开工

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
                    work = self._run_capability(plan, text, target)
                    decision = "接受并完成" if work["ok"] else "接受但未完成"
                    extra = f"执行结果：{work['check']}"
        elif u["intent"] in ("correct", "revoke"):
            ids, _ = self.talker._vocab()
            if (u.get("target") or "") in ids:
                decision, extra = self.talker._decide(u, text)
            else:
                decision, extra = self._language_rule(
                    u.get("claim") or text, revoke=(u["intent"] == "revoke"))

        fb_line = ""
        if fb and fb.get("recorded"):
            fb_line = (f"\n系统记录：这轮{'夸奖' if fb['polarity'] == 'praise' else '批评'}"
                       f"已计入状态（效价 {fb['delta_valence']:+.2f}），不是满格信任。")
        prompt = self._context(text) or "（没有更多背景）"
        r = self.gen.generate(
            SYSTEM,
            f"{prompt}\n\n用户刚才说：{text}\n\n你的决定：{decision}"
            f"{('；' + extra) if extra else ''}{fb_line}\n"
            "回答要求：用上面表里的具体状态和最近作品/失败回答，不要说你不知道自己的状态；"
            "夸奖时具体回应被夸的那件事并说明已记录，不要泛泛道谢；"
            "批评时说明你会怎么改，不要辩解；没有记录的事就说没有记录。",
            max_tokens=180, temperature=0.7)
        reply = (r["text"] or "").strip() or "……"
        self.rt.store.append("assistant_message", "karen", "self_report",
                             {"text": reply, "intent": u["intent"],
                              "decision": decision}, episode="talk")
        return {"reply": reply, "intent": u["intent"], "decision": decision,
                "work": work, "seconds": r["seconds"], "local": True}

    # ------------------------------------------------------------ choose
    def _state_text(self) -> str:
        arr = will.arrangement(self.rt.store)
        bits = []
        for a in arr.get("interests", [])[:3]:
            bits.append(f"{a.get('state')}：{a.get('object')}")
        for c in arr.get("commitments", [])[:3]:
            bits.append(f"答应过：{c.get('object')}")
        mood = arr.get("mood") or ""
        if mood:
            bits.append(f"情绪：{mood}")
        acts = payload.activity_digest(self.rt.store, 2)
        if acts:
            bits.append("刚做过：" + "；".join(a[:24] for a in acts))
        return ("；".join(bits) or "她手上没有明确的事，房间里也没什么变化。") + "。"

    def choose(self, cands: list[dict]) -> dict:
        """候选 → 个人状态 + Laya choice 信号 → 内核裁决。

        Laya 的 noul 在本机实测对命题不敏感（真命题与"在月球上散步"都给 0.1449），
        所以这里只用 choice 的相对概率，且把 wait 作为一个正常选项。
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

        # 内核规则：先看 wait，再看领先幅度；信号弱时按真实缺口顺序。
        by_title = {c["title"]: c for c in cands}
        top = max(probs.items(), key=lambda kv: kv[1]) if probs else (None, 0.0)
        second = sorted(probs.values(), reverse=True)[1] if len(probs) > 1 else 0.0
        if top[0] == "wait" or (top[0] and top[1] < 0.5) or (top[1] - second) < 0.15:
            if top[0] == "wait" and top[1] >= 0.5:
                reason = f"Laya 认为先等待（{top[1]:.2f}）"
                chosen = None
            else:
                chosen = cands[0]
                reason = (f"信号不足（top={top[0]}:{top[1]:.2f}，margin={top[1]-second:.2f}），"
                          f"按真实缺口顺序选第一个")
        else:
            chosen = by_title.get(top[0]) or cands[0]
            reason = f"Laya 选择 {top[0]}（{top[1]:.2f}）"
        self.rt.store.append("notice", "karen", "self_report",
                             {"kind": "choose",
                              "chosen": chosen["title"] if chosen else None,
                              "signal": signal,
                              "probs": {k: round(v, 3) for k, v in probs.items()},
                              "basis": reason, "state": state[:120]},
                             episode="life")
        return {"chosen": chosen, "reason": reason, "signal": signal,
                "scores": [{"title": k, "p": round(v, 3)} for k, v in probs.items()]}
