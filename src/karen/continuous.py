"""连续相处：多轮对话 + 意愿 + 工作 + 故障，全部经 payload 政策外发。

与 `display.py`（单轮展示，只发当前一句 + 房间状态）的区别：

- 它会带上有界的最近对话，所以「它」「那个」能接着上一轮理解；
- 回答「刚才在干什么」时，带的是真实动作摘要，没有记录就说没有；
- 工作请求先过意愿，接受才执行；执行需要读文件正文时，默认**阻塞**并请求授权；
- 每一次外发都先经过 `payload.build`，并在发送前记录清单（类别、字数、sha）；
- 每条消息有硬性的调用上限，工作链（worker / reviewer / explain）共用这个上限。

它不读文件、不读账本、不读日记正文，也不把私人条目放进请求。
"""
from __future__ import annotations

import json

from . import core, metering, payload
from .payload import PayloadTooLarge
from .talk import Talker, _parse                       # noqa: F401  (reuse tested parsing)

PRONOUNS = ("它", "他", "她", "那个", "这个", "这株", "那本")

# 一条用户消息最多花几次调用，包含工作链里的审查与重试。
# 理解 1 + worker 1 + reviewer 1 + explain 1 = 4，留 1 次给返修；实际由 Limiter 强制。
MAX_CALLS_PER_TURN = 5


class Limiter:
    """一条消息的调用预算。所有出网点都必须先 take()。"""

    def __init__(self, n: int = MAX_CALLS_PER_TURN):
        self.total = n
        self.left = n

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left -= 1
        return True

    @property
    def used(self) -> int:
        return self.total - self.left


class Continuous:
    def __init__(self, rt, cfg: dict, key: str, policy: dict | None = None,
                 max_calls: int = MAX_CALLS_PER_TURN):
        self.rt = rt
        self.cfg = cfg
        self.key = key
        self.policy = {**payload.DEFAULT_POLICY, **(policy or {})}
        self.max_calls = max_calls
        self.talker = Talker(rt, cfg, key)

    # ------------------------------------------------------------ preview
    def preview(self, text: str) -> dict:
        """静态可预览的部分是精确的；依赖第一轮结果的字段只能给骨架。"""
        try:
            a = self._understand_payload(text)
        except PayloadTooLarge as e:
            return {"error": str(e), "policy": self.policy}
        sk = payload.build(
            self.rt.store, text, kind="reply", policy=self.policy,
            decision="〔取决于第一轮结果〕", understanding="〔取决于第一轮结果〕",
            evidence="〔取决于第一轮结果与核对〕")
        return {
            "understand": a["manifest"],
            "understand_prompt": a["prompt"],
            "reply": {
                "known": ["current_user", "recent_turns", "activity_digest"],
                "unknown": ["decision", "evidence", "understanding", "work_result"],
                "skeleton": sk["prompt"],
                "chars_estimate": sk["manifest"]["chars"],
                "note": "决定与核对结论要等第一轮结果，这里只给骨架；"
                        "实际字数以发送前记录的清单为准。",
            },
            "policy": self.policy,
            "calls_max": self.max_calls,
            "file_text": "禁止（需要单独授权）" if not self.policy["allow_file_text"]
                         else "允许",
        }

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

    # ------------------------------------------------------------ send
    def _call(self, prompt: str, limiter: Limiter) -> dict:
        if not limiter.take():
            raise core.CallLimitExceeded(
                f"本轮调用上限 {self.max_calls} 次已到")
        return metering.call(self.rt.store, self.rt.clock, self.cfg, prompt, self.key)

    def _egress(self, stage: str, manifest: dict, limiter: Limiter) -> None:
        """发送前先记账：发了哪一类、多少字、sha 是多少。不含原文。"""
        self.rt.store.append(
            "notice", "karen", "self_report",
            {"kind": "egress", "stage": stage,
             "blocks": manifest["blocks"], "chars": manifest["chars"],
             "sha256": manifest["sha256"], "call_no": limiter.used + 1},
            episode="talk")

    def say(self, text: str) -> dict:
        text = text.strip()[:500]
        # 先构造理解载荷（此时还没写 user_message，历史里不会重复当前句）。
        try:
            a = self._understand_payload(text)
        except PayloadTooLarge as e:
            self.rt.store.append("user_message", "user", "human_testimony",
                                 {"text": text}, episode="talk")
            return self._fault("payload", "这一条放不下必需内容，没有发送。",
                               detail=str(e))
        self.rt.store.append("user_message", "user", "human_testimony",
                             {"text": text}, episode="talk")
        limiter = Limiter(self.max_calls)
        try:
            return self._turn(text, a, limiter)
        except core.BudgetExhausted as e:
            return self._fault("budget", "额度不足，理解请求没有发出。", detail=str(e))
        except core.CallLimitExceeded as e:
            return self._fault("limit", str(e), detail="已发出的部分仍有效")
        except core.ProviderUnavailable as e:
            return self._fault("provider", "模型配置不可用，请求没有发出。", detail=str(e))
        except Exception as e:                             # noqa: BLE001
            return self._fault("error", "处理时出错，状态已保存。",
                               detail=type(e).__name__)

    def _fault(self, kind: str, note: str, *, detail: str = "",
               work: dict | None = None, calls: int = 0) -> dict:
        """故障时保留状态、说清原因，不假装执行，也不自动续额。"""
        text = note + (f"（{detail}）" if detail else "")
        self.rt.store.append("notice", "karen", "self_report",
                             {"kind": "fault", "fault": kind, "text": text},
                             episode="talk")
        return {"reply": None, "fault": kind, "notice": text, "intent": None,
                "work": ({"ok": work.get("ok"), "path": work.get("path"),
                          "check": work.get("check")} if work else None),
                "calls": calls}

    @staticmethod
    def _sent_note(r: dict, what: str) -> str:
        """HTTP 错误说明请求已经到达服务端；连接错误则确实可能没发出去。"""
        err = str(r.get("error") or "")
        if err.startswith("HTTP "):
            return f"{what}已到达服务端（{err}），结果未知。"
        return f"{what}没有拿到回应（{err or '连接失败'}），可能未送达。"

    # ------------------------------------------------------------ turn
    def _turn(self, text: str, a: dict, limiter: Limiter) -> dict:
        self._egress("understand", a["manifest"], limiter)
        r = self._call(a["prompt"], limiter)
        if r.get("status") != "ok" or not (r.get("text") or "").strip():
            return self._fault("model", self._sent_note(r, "理解请求"),
                               calls=limiter.used)

        u = _parse(r["text"])
        if not u["valid"]:
            # 这是一次成功的往返，只是没解析出意图：如实说没听懂，不编造。
            reply = "我没听明白你的意思，能再说一遍吗？"
            self.rt.store.append("assistant_message", "karen", "self_report",
                                 {"text": reply, "understood": False}, episode="talk")
            return {"reply": reply, "understood": False, "intent": None,
                    "payload": {"understand": a["manifest"]}, "calls": limiter.used}

        target = self.resolve_target(text, u)
        u["target"] = target
        decision, extra = self.talker._decide(u, text)

        work = None
        if u["intent"] == "work" and str(decision).startswith("accept"):
            from .work import run as work_run
            work = work_run(self.rt, self.cfg, self.key, text, target,
                            allow_file_text=self.policy["allow_file_text"],
                            file_char_limit=self.policy.get("max_file_chars", 1200),
                            limiter=limiter, allow_retry=False)
            if work.get("blocked") == "file_text":
                decision = "接受，但没有执行：需要文件正文外发授权"
                extra = ("；执行结果：目标在工作区里，读它就会把文件内容发出去，"
                         "这不在已批准的范围内").strip("；")
            elif work.get("ok"):
                decision = "接受并已完成"
                extra = (extra + f"；执行结果：已产出 {work.get('path')}，"
                         f"验收 {work.get('check')}").strip("；")
            else:
                decision = "接受但未通过验收"
                extra = (extra + f"；执行结果：{work.get('explain') or work.get('check')}"
                         ).strip("；")

        try:
            b = self._reply_payload(text, decision, extra, u.get("understanding") or "")
        except PayloadTooLarge as e:
            return self._fault("payload", "决定与依据放不进一次请求，回复没有生成。",
                               detail=str(e), work=work, calls=limiter.used)

        self._egress("reply", b["manifest"], limiter)
        try:
            rr = self._call(b["prompt"], limiter)
        except core.BudgetExhausted as e:
            return self._fault("budget", "理解已经完成，但额度在回复前用完，回复没有生成。",
                               detail=str(e), work=work, calls=limiter.used)
        except core.CallLimitExceeded as e:
            return self._fault("limit", "理解已经完成，但本轮调用上限到了，回复没有生成。",
                               detail=str(e), work=work, calls=limiter.used)
        if rr.get("status") != "ok" or not (rr.get("text") or "").strip():
            return self._fault("model", self._sent_note(rr, "回复请求")
                               + " 这条消息没有写成她的回复。",
                               work=work, calls=limiter.used)

        reply = (rr["text"] or "").strip()
        self.rt.store.append("assistant_message", "karen", "self_report",
                             {"text": reply, "intent": u["intent"],
                              "decision": decision, "target": target},
                             episode="talk")
        return {"reply": reply, "understood": True, "intent": u["intent"],
                "decision": decision, "target": target,
                "work": ({"ok": work.get("ok"), "path": work.get("path"),
                          "check": work.get("check"),
                          "blocked": work.get("blocked")} if work else None),
                "payload": {"understand": a["manifest"], "reply": b["manifest"]},
                "calls": limiter.used,
                "tokens_in": (r["in_tokens"] or 0) + (rr["in_tokens"] or 0),
                "tokens_out": (r["out_tokens"] or 0) + (rr["out_tokens"] or 0)}
