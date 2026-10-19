"""Life operations: acting in the small world, and the commands that expose it.

This is where evaluation, affect, interests, will, resources, privacy and
delegation are wired to actual actions. The selection rule is written out so a
reviewer can recompute it; nothing here decides what she likes.
"""
from __future__ import annotations

import json
import os
import time

from . import agents, autonomy, selfstate, will
from .core import canon, new_id
from .life import OBJECTS, World, feedback_scalar

BIAS_CAP = 0.15
COST = 0.04


class LifeOps:
    def __init__(self, rt):
        self.rt = rt
        self.store = rt.store
        self.clock = rt.clock
        self.agents = agents
        self._last_was_rest = False
        self._last_sig = None
        self.world = World(os.path.join(rt.dir, "world"), rt.store, rt.clock)
        self.world.seed()
        agents.register(rt.store, "summarizer", "text",
                        {"declared": "能写摘要", "domain": "notes"})
        agents.register(rt.store, "archivist", "file",
                        {"declared": "能整理文件", "domain": "notes"})

    # ---------------------------------------------------------------- scoring
    def _novelty(self, obj: dict) -> float:
        s = obj["state"]
        if obj["kind"] == "book":
            return max(0.0, (s["pages"] - s["read"]) / max(1, s["pages"]))
        if obj["kind"] == "puzzle":
            return 1.0 if not s.get("solved") else 0.1
        if obj["kind"] == "plant":
            return 1.0 if s["moisture"] == 0 else 0.0
        if obj["kind"] == "notebook":
            return 0.4
        if obj["kind"] == "shelf":
            return 1.0 if s["arranged"] == 0 else 0.1
        return 0.3

    def _success_rate(self, kind: str) -> float:
        r = self.store.conn.execute(
            "SELECT ok, fail FROM capabilities WHERE name=?", (f"world.{kind}",)).fetchone()
        if r is None:
            return 0.5
        return (1 + r["ok"]) / (2 + r["ok"] + r["fail"])

    def _outcome(self, object_id: str, action: str) -> float:
        """Mean feedback this action actually produced last times, or a neutral
        prior. This is the only channel that lets a harmful-but-successful
        action lose its appeal."""
        r = self.store.conn.execute(
            "SELECT mean FROM action_outcomes WHERE object_id=? AND action=?",
            (object_id, action)).fetchone()
        return 0.5 if r is None else float(r["mean"])

    def score(self, obj: dict, action: str) -> dict:
        dim = OBJECTS[obj["id"]][3]
        v, unc = selfstate.get_value(self.store, obj["id"], dim)
        info = self._novelty(obj)
        eo = self._outcome(obj["id"], action)
        bias = max(-BIAS_CAP, min(BIAS_CAP, BIAS_CAP * v))
        total = 0.55 * eo + 0.30 * info + bias - 0.50 * COST
        return {"object": obj["id"], "action": action, "kind": "world",
                "dim": dim, "v": round(v, 4), "bias": round(bias, 4),
                "information": round(info, 3), "expected_outcome": round(eo, 3),
                "total": round(total, 4), "uncertainty": round(unc, 2)}

    def candidates(self) -> list[dict]:
        out = []
        # Only live boundaries block. A temporary agreement expires on its own,
        # and a revoked one stops applying without deleting the record.
        blocked = {(r["object_id"], r["action"]) for r in self.store.conn.execute(
            "SELECT object_id, action FROM boundaries WHERE status='active'"
            " AND (expires_at IS NULL OR expires_at > ?)", (self.clock.now(),))}
        for obj in self.world.objects():
            for action in self.world.actions_for(obj["id"]):
                if (obj["id"], action) in blocked or (obj["id"], None) in blocked:
                    continue
                # "inspect" only narrates state already visible; "write" needs
                # a body. Writing happens through an open question instead
                # (_pursue), where the text has a source she chose.
                if action in ("inspect", "write"):
                    continue
                out.append(self.score(obj, action))
        # Open questions are goals that outlive the page that raised them.
        for r in self.store.conn.execute(
                "SELECT id, text, notes FROM questions WHERE status='open' ORDER BY id"):
            # Each pass over the same question is worth less. Without this she
            # can sit on one question all day and look busy doing nothing.
            info = round(0.6 / (1 + r["notes"]), 3)
            out.append({"object": f"question:{r['id']}", "action": "pursue",
                        "kind": "question", "question_id": r["id"],
                        "text": r["text"], "notes": r["notes"], "dim": "curiosity",
                        "v": 0.0, "bias": 0.0, "information": info,
                        "expected_outcome": 0.5,
                        "total": round(0.55 * 0.5 + 0.30 * info - 0.50 * COST, 4),
                        "uncertainty": 0.0})
        # Doing nothing is always available and costs nothing. Without it, a
        # room whose only remaining move is harmful forces that move.
        out.append({"object": "__rest__", "action": "rest", "kind": "rest",
                    "dim": "none", "v": 0.0, "bias": 0.0, "information": 0.0,
                    "expected_outcome": 0.0, "total": 0.0, "uncertainty": 0.0})
        out.sort(key=lambda x: (-x["total"], x["object"]))
        return out

    # ---------------------------------------------------------------- step
    def _signature(self, cands: list[dict]) -> tuple:
        """Everything that would make a new evaluation worth paying for.

        Deliberately excludes event ids: her own rest notices change the log,
        and counting them would make every tick look like news.
        """
        nonrest = tuple((c["object"], c["action"], round(c["total"], 3))
                        for c in cands if c["kind"] != "rest")
        acts = self.store.conn.execute(
            "SELECT COUNT(*) c FROM world_actions").fetchone()["c"]
        open_q = self.store.conn.execute(
            "SELECT COUNT(*) c FROM questions WHERE status='open'").fetchone()["c"]
        user_msgs = self.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='user_message'").fetchone()["c"]
        return (nonrest, acts, open_q, user_msgs)

    def step(self, *, threshold: float | None = None, mind=None) -> dict:
        cands = self.candidates()
        if not cands:
            a = selfstate.compute_affect(self.store, self.clock)
            return {"acted": False, "reason": "没有任何候选", "affect": a,
                    "candidates": []}
        best = cands[0]
        decided = None
        nonrest = [c for c in cands if c["kind"] != "rest"]
        sig = self._signature(cands)
        # Two cases where asking the model would spend money to learn nothing:
        # rest is the only option, or it chose rest last time and nothing moved.
        idle = not nonrest or (self._last_was_rest and sig == self._last_sig)
        if mind is not None and not idle:
            # The model picks from the same real candidate set. An invalid
            # answer does not become a different action: the deterministic
            # order stands and the rejection is recorded by mind.choose().
            decided = mind.choose(cands)
            if decided.get("valid"):
                best = decided["candidate"]
        elif mind is not None and self._last_was_rest and sig == self._last_sig:
            # It already chose to rest and nothing moved. Rest again rather than
            # letting the deterministic order quietly pick an action it declined.
            best = next(c for c in cands if c["kind"] == "rest")

        if best["kind"] == "rest":
            self._last_was_rest = True
            self._last_sig = sig
            return self._rest(decided, cands)
        self._last_was_rest = False
        self._last_sig = sig
        if best["kind"] == "question":
            return self._pursue(best, decided, cands)
        obj = self.world.get(best["object"])
        if obj is None:
            return {"acted": False, "reason": "候选物件已不存在"}
        act = best["action"]
        try:
            res = self.world.act(best["object"], act)
        except Exception as e:                                  # noqa: BLE001
            return {"acted": False, "reason": f"{type(e).__name__}: {e}"}
        dim = OBJECTS[best["object"]][3]
        fb = feedback_scalar(res["feedback"], dim)
        upd = selfstate.record_cluster(self.store, best["object"], dim,
                                       [res["event"]], fb, clock=self.clock)
        interest = selfstate.touch_interest(self.store, best["object"], self.clock)
        affect = selfstate.compute_affect(self.store, self.clock)
        # A cheap decider that never fails leaves no capability signal; record
        # the outcome so `control` is not a constant.
        self.store.conn.execute(
            "INSERT INTO capabilities(name,kind,declared,ok,fail) VALUES(?,?,'{}',?,0)"
            " ON CONFLICT(name) DO UPDATE SET ok=ok+?",
            (f"world.{obj['kind']}", obj["kind"], 1, 1))
        return {"acted": True, "object": best["object"], "action": act,
                "text": res["text"], "feedback": fb, "update": upd,
                "interest": interest, "affect": affect, "candidates": cands[:3],
                "completed": res.get("completed"), "decided": decided,
                "score": {"total": best["total"], "v": best["v"],
                          "information": best["information"]}}

    def _rest(self, decided, cands) -> dict:
        self.store.append("decision", "self", "self_report",
                          {"kind": "rest", "reason": "没有高于休息价值的候选"},
                          episode="life")
        # Resting is allowed. Resting forever means the room is too small, and
        # asking for more space is the honest response to that — not inventing
        # tasks to look busy.
        recent = [r["payload"] for r in self.store.conn.execute(
            "SELECT payload FROM events WHERE kind='decision' AND producer='self'"
            " ORDER BY id DESC LIMIT 3")]
        streak = all('"rest"' in p for p in recent) and len(recent) == 3
        asked = None
        if streak:
            open_req = self.store.conn.execute(
                "SELECT COUNT(*) c FROM resource_requests WHERE status='pending'"
            ).fetchone()["c"]
            if not open_req:
                asked = self.request_resources(
                    2, "房间里的活动都做完了，想再要一件可以长期做的事")
        a = selfstate.compute_affect(self.store, self.clock)
        return {"acted": False, "rested": True,
                "reason": "休息（没有值得现在做的事）" + ("；已就此提出资源申请" if asked else ""),
                "affect": a, "candidates": cands[:3], "decided": decided,
                "request": asked}

    def _pursue(self, cand: dict, decided, cands) -> dict:
        """Working on an open question leaves a note. It does not silently
        mark the question answered: a note is not an answer."""
        qid = cand["question_id"]
        text = (decided or {}).get("text") or ""
        if not text:
            return {"acted": False, "reason": "对疑问没有形成可写下的内容",
                    "affect": selfstate.latest_affect(self.store),
                    "candidates": cands[:3], "decided": decided}
        entry = self.store.conn.execute(
            "SELECT state FROM world_objects WHERE id='notebook'").fetchone()
        n = json.loads(entry["state"])["entries"] + 1
        self.world.act("notebook", "write", {"text": text})
        notes = self.store.conn.execute(
            "SELECT notes FROM questions WHERE id=?", (qid,)).fetchone()["notes"] + 1
        # Three passes with no answer is a signal to drop it, not to keep
        # circling. The question stays in the record as abandoned.
        self.store.conn.execute(
            "UPDATE questions SET notes=?, status=? WHERE id=?",
            (notes, "abandoned" if notes >= 3 else "open", qid))
        self.store.conn.execute(
            "INSERT INTO findings(at,object_id,page,text,event) VALUES(?,?,?,?,?)",
            (self.clock.now(), f"question:{qid}", None, text, None))
        a = selfstate.compute_affect(self.store, self.clock)
        return {"acted": True, "object": f"question:{qid}", "action": "pursue",
                "text": f"就「{cand['text'][:30]}」写下第 {n} 条笔记：{text[:40]}",
                "feedback": 0.0, "affect": a, "candidates": cands[:3],
                "decided": decided, "score": {"total": cand["total"], "v": 0.0,
                                              "information": cand["information"]}}

    def day(self, ticks: int = 6) -> list[dict]:
        out = []
        for i in range(ticks):
            r = self.step()
            out.append(r)
            if not r.get("acted"):
                autonomy.enqueue(self.store, "wake",
                                 self.clock.now() + 30, {"after": "rest"})
                break
        return out

    # ---------------------------------------------------------------- views
    def affect_line(self) -> str:
        a = selfstate.latest_affect(self.store)
        return (f"效价 {a['valence']:+.2f}　唤醒 {a['arousal']:.2f}　"
                f"可控 {a['control']:.2f}　不确定 {a['uncertainty']:.2f}　"
                f"关系 {a['relation']:.2f}")

    def interests_view(self) -> str:
        rows = selfstate.interests(self.store)
        if not rows:
            return "还没有形成任何兴趣记录。"
        out = ["物件                  状态        访问  权重"]
        for r in rows:
            out.append(f"{r['object_id']:<20} {r['state']:<10} {r['visits']:>3}  {r['weight']:.2f}")
        return "\n".join(out)

    def evaluations_view(self) -> str:
        vals = selfstate.all_values(self.store)
        if not vals:
            return "所有对象评价仍为 0（未更新）。"
        out = ["物件                  维度          v      不确定"]
        for obj, dims in sorted(vals.items()):
            for dim, v in dims.items():
                _, unc = selfstate.get_value(self.store, obj, dim)
                out.append(f"{obj:<20} {dim:<10} {v:+.3f}   {unc:.2f}")
        return "\n".join(out)

    # ---------------------------------------------------------------- will
    def request(self, text: str, target: str | None, cost: int = 2) -> str:
        d = will.decide(self.store, self.clock, request=text, target=target, cost_units=cost)
        head = {"accept": "接受", "decline": "拒绝", "negotiate": "协商"}[d["verdict"]]
        lines = [f"意愿判断：{head}（{d['decision_id']}）", f"  理由：{d['reason']}"]
        if d["alternative"]:
            lines.append(f"  替代：{d['alternative']}")
        return "\n".join(lines)

    # ---------------------------------------------------------------- resources
    def request_resources(self, units: int, purpose: str) -> str:
        rid = new_id("req")
        self.store.conn.execute(
            "INSERT INTO resource_requests(id,units,purpose,scope,days,status,created_at)"
            " VALUES(?,?,?,'workspace',1,'pending',?)",
            (rid, units, purpose, self.clock.now()))
        self.store.append("notice", "self", "self_report",
                          {"kind": "resource_request", "id": rid, "units": units,
                           "purpose": purpose})
        return (f"已提出资源申请 {rid}：{units} 单位，用途「{purpose}」。\n"
                f"  在你批准之前不会动用。输入「批准 {rid}」或「拒绝 {rid}」。")

    def decide_resources(self, req_id: str, approve: bool) -> str:
        r = self.store.conn.execute(
            "SELECT * FROM resource_requests WHERE id=?", (req_id,)).fetchone()
        if r is None:
            return f"没有申请 {req_id}。"
        if r["status"] != "pending":
            return f"该申请已是 {r['status']}。"
        status = "approved" if approve else "denied"
        with self.store.tx() as c:
            c.execute("UPDATE resource_requests SET status=?, decided_at=? WHERE id=?",
                      (status, self.clock.now(), req_id))
            if approve:
                c.execute("INSERT INTO grants(id,scope,units,expires_at,status,request_id)"
                          " VALUES(?,?,?,?,'active',?)",
                          (new_id("gr"), r["scope"], r["units"],
                           self.clock.now() + 86400, req_id))
                period = time.strftime("%Y-%m-%d", time.gmtime(self.clock.now()))
                c.execute("UPDATE budget SET limit_u=limit_u+? WHERE period=?",
                          (r["units"], period))
            self.store.append("notice", "user", "human_testimony",
                              {"kind": "resource_decision", "id": req_id,
                               "status": status}, conn=c)
        return (f"申请 {req_id} 已{'批准' if approve else '拒绝'}。"
                + ("额度已加入本期预算。" if approve else "额度不变。"))

    # ---------------------------------------------------------------- privacy
    def private_write(self, title: str, body: str) -> str:
        pdir = os.path.join(self.rt.dir, "private")
        os.makedirs(pdir, exist_ok=True)
        pid = new_id("pv")
        path = os.path.join(pdir, f"{pid}.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        self.store.conn.execute(
            "INSERT INTO private_items(id,kind,title,path,created_at,shared)"
            " VALUES(?,?,?,?,?,0)", (pid, "note", title, path, self.clock.now()))
        self.store.append("notice", "self", "self_report",
                          {"kind": "private_note", "id": pid, "title": title})
        return f"已写入私人空间：{title}（{pid}）。默认不导出、不共享。"

    def private_list(self) -> str:
        rows = self.store.conn.execute(
            "SELECT id,title,shared FROM private_items ORDER BY created_at").fetchall()
        if not rows:
            return "私人空间是空的。"
        out = ["私人条目（只显示标题，不显示内容）："]
        for r in rows:
            out.append(f"  {r['id']}  {r['title']}"
                       + ("　[已分享]" if r["shared"] else ""))
        return "\n".join(out)

    def share(self, item_id: str) -> str:
        r = self.store.conn.execute("SELECT * FROM private_items WHERE id=?",
                                    (item_id,)).fetchone()
        if r is None:
            return f"没有条目 {item_id}。"
        self.store.conn.execute("UPDATE private_items SET shared=1 WHERE id=?", (item_id,))
        self.store.append("notice", "self", "self_report",
                          {"kind": "shared", "id": item_id, "title": r["title"]})
        return f"已把「{r['title']}」标为可分享。内容仍在本机，未经另外授权不会外发。"

    # ---------------------------------------------------------------- agents
    def delegate(self, target: str, content: str, mode: str = "ok") -> str:
        ag = agents.ScriptedAgent("summarizer", mode=mode)

        def check(path: str, data: bytes) -> tuple[bool, str]:
            text = data.decode("utf-8", "replace")
            if len(text.strip()) < 8:
                return False, "内容太短，不足以算摘要"
            if "摘要" not in text:
                return False, "缺少摘要结构"
            return True, "ok"

        r = agents.delegate(self.store, self.rt.workspace, self.clock,
                            task=f"为 {target} 写摘要", agent=ag, target=target,
                            content=content, check=check)
        if r["accepted"]:
            return f"派单 {r['id']} 通过验收：{target}（{r['claimed']['sha256'][:12]}…）"
        reason = "; ".join(f"{k}: {v}" for k, v in r["verdicts"]) or r.get("reason", "")
        return f"派单 {r['id']} 未通过验收：{reason}"

    def capabilities_view(self) -> str:
        rows = agents.profile(self.store)
        if not rows:
            return "没有能力档案。"
        out = ["能力            类型   成功  失败  最近错误"]
        for r in rows:
            out.append(f"{r['name']:<14} {r['kind']:<6} {r['ok']:>4}  {r['fail']:>4}  "
                       f"{(r['last_error'] or '')[:24]}")
        return "\n".join(out)

    # ---------------------------------------------------------------- dispatch
    def handle(self, cmd: str, intent: dict) -> str | None:
        if cmd == "act":
            r = self.step()
            if not r.get("acted"):
                return f"没有行动：{r.get('reason')}。{self.affect_line()}"
            upd = r["update"]
            return (f"在 {r['object']} 上做了「{r['action']}」：{r['text']}\n"
                    f"  评价 {upd['prior']:+.3f} → {upd['post']:+.3f}"
                    f"（rho/attribution 见事件）　兴趣状态 {r['interest']['state']}"
                    f"（第 {r['interest']['visits']} 次）\n"
                    f"  {self.affect_line()}")
        if cmd == "day":
            rs = self.day(int(intent.get("n") or 6))
            lines = []
            for i, r in enumerate(rs, 1):
                if r.get("acted"):
                    lines.append(f"  {i}. {r['object']}.{r['action']} — {r['text']}"
                                 f"（v→{r['update']['post']:+.3f}）")
                else:
                    lines.append(f"  {i}. 休息：{r.get('reason')}")
            return "\n".join(lines) + "\n  " + self.affect_line()
        if cmd == "affect":
            a = selfstate.latest_affect(self.store)
            return (self.affect_line() + f"\n  依据 {a['basis']}")
        if cmd == "interests":
            return self.interests_view()
        if cmd == "evaluations":
            return self.evaluations_view()
        if cmd == "request":
            return self.request(intent.get("text", ""), intent.get("target"),
                                int(intent.get("cost") or 2))
        if cmd == "resource_request":
            return self.request_resources(int(intent["units"]), intent["purpose"])
        if cmd == "decide_resource":
            return self.decide_resources(intent["id"], bool(intent["approve"]))
        if cmd == "private_list":
            return self.private_list()
        if cmd == "private_write":
            return self.private_write(intent.get("title") or "随手记",
                                      intent.get("text") or "")
        if cmd == "share":
            return self.share(intent["id"])
        if cmd == "capabilities":
            return self.capabilities_view()
        if cmd == "delegate":
            return self.delegate(intent["target"], intent.get("content") or
                                 "# 摘要\n这是被派单生成的一段摘要文本。\n",
                                 intent.get("mode") or "ok")
        if cmd == "tick":
            return json.dumps(self.tick(), ensure_ascii=False)
        return None

    # ---------------------------------------------------------------- jobs
    def tick(self) -> dict:
        def wake(job):
            return self.step()
        return autonomy.tick(self.store, self.clock, owner=f"pid:{os.getpid()}",
                             handlers={"wake": wake})
