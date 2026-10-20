"""连续相处：多轮对话 + 意愿 + 工作 + 故障，全部经 payload 政策外发。

与 `display.py`（单轮展示，只发当前一句 + 房间状态）的区别：

- 它会带上有界的最近对话，所以「它」「那个」能接着上一轮理解；
- 回答「刚才在干什么」时，带的是真实动作摘要，没有记录就说没有；
- 工作请求先过意愿，接受才执行，执行的验收结果由内核写进回复依据；
- 每一次外发都先经过 `payload.build`，可离线预览，默认不授权外发。

它不读文件、不读账本、不读日记正文，也不把私人条目放进请求。
"""
from __future__ import annotations

import json

from . import core, metering, payload
from .talk import Talker, _parse, check_claim          # noqa: F401  (reuse tested parsing)

PRONOUNS = ("它", "他", "她", "那个", "这个", "这株", "那本")


class Continuous:
    def __init__(self, rt, cfg: dict, key: str, policy: dict | None = None):
        self.rt = rt
        self.cfg = cfg
        self.key = key
        self.policy = {**payload.DEFAULT_POLICY, **(policy or {})}
        self.talker = Talker(rt, cfg, key)

    # ------------------------------------------------------------ preview
    def preview(self, text: str) -> dict:
        """完全离线：算出会发什么，不调用模型、不写事件。"""
        a = self._understand_payload(text)
        b = self._reply_payload(text, "（这一步由内核决定）", "（无）", "（推测）")
        return {"understand": a["manifest"], "reply": b["manifest"],
                "sample": a["prompt"][:1200],
                "policy": self.policy}

    # ------------------------------------------------------------ payloads
    def _vocab(self):
        ids = [r["id"] for r in self.rt.store.conn.execute("SELECT id FROM world_objects")]
        return ids, ["read", "water", "attempt", "arrange", "write", "pursue"]

    def _understand_payload(self, text: str) -> dict:
        ids, acts = self._vocab()
        return payload.build(self.rt.store, text, kind="understand",
                             policy=self.policy,
                             objects=", ".join(ids), actions=", ".join(acts))

    def _reply_payload(self, text: str, decision: str, evidence: str,
                       understanding: str) -> dict:
        return payload.build(self.rt.store, text, kind="reply",
                             policy=self.policy, decision=decision,
                             evidence=evidence, understanding=understanding)

    # ------------------------------------------------------------ target
    def resolve_target(self, text: str, u: dict) -> str | None:
        ids, _ = self._vocab()
        if u.get("target") in ids:
            return u["target"]
        # 工作目标可以是 workspace 里的路径，不是房间对象，别把它当成无效值丢掉。
        t = (u.get("target") or "").strip()
        if t and ("/" in t or "." in t):
            return t
        if any(p in text for p in PRONOUNS):
            row = self.rt.store.conn.execute(
                "SELECT payload FROM events WHERE kind IN"
                " ('user_message','assistant_message')"
                " AND json_extract(payload,'$.target') IS NOT NULL"
                " ORDER BY id DESC LIMIT 1").fetchone()
            if row:
                try:
                    t = json.loads(row["payload"]).get("target")
                except Exception:                          # noqa: BLE001
                    t = None
                if t in ids:
                    return t
        return self.talker._guess_target(text)

    # ------------------------------------------------------------ turn
    def say(self, text: str) -> dict:
        text = text.strip()[:500]
        self.rt.store.append("user_message", "user", "human_testimony",
                             {"text": text}, episode="talk")
        try:
            return self._turn(text)
        except core.BudgetExhausted as e:
            return self._fault("budget", f"额度已用完，这句话没有发出去。（{e}）")
        except core.ProviderUnavailable as e:
            return self._fault("provider", f"模型不可用，这句话没有发出去。（{e}）")
        except Exception as e:                             # noqa: BLE001
            return self._fault("error", f"处理时出错，状态已保存：{type(e).__name__}")

    def _fault(self, kind: str, note: str) -> dict:
        """故障时保留状态、说清原因，不假装执行，也不自动续额。"""
        self.rt.store.append("notice", "karen", "self_report",
                             {"kind": "fault", "fault": kind, "text": note},
                             episode="talk")
        return {"reply": None, "fault": kind, "notice": note, "intent": None}

    def _turn(self, text: str) -> dict:
        a = self._understand_payload(text)
        r = metering.call(self.rt.store, self.rt.clock, self.cfg, a["prompt"], self.key)
        if r.get("status") != "ok" or not (r.get("text") or "").strip():
            # A failed call is not a failure to understand. Saying "我没听明白"
            # here would blame the user for the model being down.
            return self._fault("model", f"模型这次没有回应（{r.get('status')}"
                                        f"{'：' + r['error'] if r.get('error') else ''}），"
                                        "这句话没有发出去。")
        u = _parse(r["text"])
        if not u["valid"]:
            reply = "我没听明白你的意思，能再说一遍吗？"
            self.rt.store.append("assistant_message", "karen", "self_report",
                                 {"text": reply, "understood": False}, episode="talk")
            return {"reply": reply, "understood": False, "intent": None,
                    "payload": a["manifest"]}

        target = self.resolve_target(text, u)
        u["target"] = target
        decision, extra = self.talker._decide(u, text)

        work = None
        if u["intent"] == "work" and str(decision).startswith("accept"):
            from .work import run as work_run
            work = work_run(self.rt, self.cfg, self.key, text, target)
            if work.get("ok"):
                decision = "接受并已完成"
                extra = (extra + f"；执行结果：已产出 {work.get('path')}，"
                         f"验收 {work.get('check')}").strip("；")
            else:
                decision = "接受但未通过验收"
                extra = (extra + f"；执行结果：{work.get('explain') or work.get('check')}"
                         ).strip("；")

        b = self._reply_payload(text, decision, extra, u.get("understanding") or "")
        rr = metering.call(self.rt.store, self.rt.clock, self.cfg, b["prompt"], self.key)
        reply = (rr["text"] or "").strip() or "……"

        self.rt.store.append("assistant_message", "karen", "self_report",
                             {"text": reply, "intent": u["intent"],
                              "decision": decision, "target": target},
                             episode="talk")
        return {"reply": reply, "understood": True, "intent": u["intent"],
                "decision": decision, "target": target,
                "work": ({"ok": work.get("ok"), "path": work.get("path"),
                          "check": work.get("check")} if work else None),
                "payload": {"understand": a["manifest"], "reply": b["manifest"]},
                "tokens_in": (r["in_tokens"] or 0) + (rr["in_tokens"] or 0),
                "tokens_out": (r["out_tokens"] or 0) + (rr["out_tokens"] or 0)}
