"""本地模式：本地生成 + Laya 判断 + Wiki 取证 + 项目，不碰云端额度。

职责边界：
- 模型（本地 7B / Laya）提供理解、候选、判断信号与措辞；
- 内核（will / claims / verify_work / flows）保留权限、状态更新与验收；
- Laya 的概率只是证据之一，选哪个项目、接不接活由内核按状态与规则决定并记录依据。
"""
from __future__ import annotations

import json

from . import payload, verify_work, will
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
        parts = []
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
            '"claim":"","temporary":false,"understanding":"一句话"}',
            f"用户说：{text}", max_tokens=120, temperature=0.2)
        u = _parse(r["text"])
        if not u.get("valid"):
            u = {"valid": True, "intent": "chat", "target": None, "action": None,
                 "claim": "", "temporary": False,
                 "understanding": (r["text"] or "")[:60]}
        return u

    # ------------------------------------------------------------ work (local)
    def _local_work(self, text: str, target: str | None) -> dict:
        material = ""
        if target:
            try:
                material = self.rt.workspace.execute("read", target).get("text") or ""
            except Exception as e:                       # noqa: BLE001
                return {"ok": False, "check": f"读不到材料：{type(e).__name__}",
                        "path": None, "verdict": "accept"}
        if not material:
            return {"ok": False, "check": "没有可读的材料", "path": None,
                    "verdict": "accept"}

        out = self.gen.generate(
            "把材料压成三条要点，每条以 '- ' 开头、不少于 6 字，只输出要点本身。",
            f"任务：{text}\n\n材料：\n{material[:1200]}", max_tokens=260)
        text_out = (out["text"] or "").strip()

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

    # ------------------------------------------------------------ say
    def say(self, text: str) -> dict:
        text = text.strip()[:400]
        self.rt.store.append("user_message", "user", "human_testimony",
                             {"text": text}, episode="talk")
        u = self.understand(text)
        decision, extra, work = "回应", "", None

        if u["intent"] == "work":
            target = u.get("target") or None
            d = will.decide(self.rt.store, self.rt.clock, request=text,
                            target=target, cost_units=2)
            if d["verdict"] != "accept":
                decision = f"{d['verdict']}：{d['reason']}"
            else:
                work = self._local_work(text, target)
                decision = "接受并完成" if work["ok"] else "接受但未通过验收"
                extra = f"执行结果：{work['check']}"
        elif u["intent"] in ("correct", "revoke"):
            decision, extra = self.talker._decide(u, text)

        prompt = self._context(text) or "（没有更多背景）"
        r = self.gen.generate(SYSTEM, f"{prompt}\n\n用户刚才说：{text}\n\n你的决定：{decision}"
                                      f"{('；' + extra) if extra else ''}",
                              max_tokens=180, temperature=0.7)
        reply = (r["text"] or "").strip() or "……"
        self.rt.store.append("assistant_message", "karen", "self_report",
                             {"text": reply, "intent": u["intent"],
                              "decision": decision}, episode="talk")
        return {"reply": reply, "intent": u["intent"], "decision": decision,
                "work": work, "seconds": r["seconds"], "local": True}

    # ------------------------------------------------------------ choose
    def choose(self, cands: list[dict]) -> dict:
        """候选 → 个人状态 + Laya 信号 → 内核决定。依据全部落库。"""
        if not cands:
            return {"chosen": None, "reason": "没有候选，等待"}
        arr = will.arrangement(self.rt.store)
        busy = [a for a in arr.get("interests", []) if a.get("state") == "maintained"]
        scores = []
        state_text = (f"她当前正在进行：{busy[0]['object']}。" if busy else "她手上没有在做的事。")
        for c in cands:
            p = None
            if self.laya:
                try:
                    r = self.laya.decide(state_text, {
                        "type": "noul",
                        "proposition": f"现在适合开始「{c['title']}」这件事"})
                    p = (r.get("answers", {}).get("decision", {}) or {}).get(
                        "answer_confidence") or r.get("probability")
                except Exception:                        # noqa: BLE001
                    p = None
            scores.append({"title": c["title"], "laya_p": p, "cand": c})
        # 内核规则：有 Laya 概率就按它排；没有就按候选顺序（来自真实缺口）。
        ranked = sorted(scores, key=lambda s: (s["laya_p"] is None, -(s["laya_p"] or 0)))
        chosen = ranked[0]
        basis = ("Laya 判断" if chosen["laya_p"] is not None else "真实缺口顺序") + \
                (f"；她正在进行 {busy[0]['object']}" if busy else "")
        self.rt.store.append("notice", "karen", "self_report",
                             {"kind": "choose", "chosen": chosen["title"],
                              "scores": [{"title": s["title"], "p": s["laya_p"]}
                                         for s in scores], "basis": basis},
                             episode="life")
        return {"chosen": chosen["cand"], "basis": basis,
                "scores": [{"title": s["title"], "p": s["laya_p"]} for s in scores]}
