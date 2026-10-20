"""Talking to her, rather than querying a model that happens to be nearby.

Division of labour, enforced in code:

  the model   understands the sentence, and words the answer
  the kernel  decides what she does about it, from her own state

The model returns an intent. It never returns "accept" or "decline": those come
from `will.decide`, which reads cooperation, current commitments and affect.
A correction ("stop watering the mint") is written to `boundaries`, which
candidate generation consults, so it holds after the conversation ends and after
a restart, and no later model output can wander past it.
"""
from __future__ import annotations

import json
import re

from . import claims, metering, will
from .core import new_id

INTENTS = ("chat", "work", "correct", "revoke", "question")
DISCOURSES = ("chat", "question", "hypothetical", "quotation",
              "evaluation", "request")
PURPOSES = ("identity_pref", "autonomy_plan", "companionship", "recall",
            "activity_query", "ownership", "evaluation", "rule_change", "explanation",
            "smalltalk", "execute", "boundary", "state_query", "relationship",
            "permission", "privacy", "other")
REFERENCES = ("current", "previous_topic", "previous_statement",
              "third_party", "none")
OWNERS = ("user", "karen", "shared", "unknown")
OBJECT_KINDS = ("private_note", "document", "permission", "project", "other", "unknown")
VISIBILITIES = ("private", "shared", "public", "unknown")


def _str(v, n: int) -> str:
    return v.strip()[:n] if isinstance(v, str) else ""


def _enum(v, allowed):
    """严格单值：只接受白名单里的一个值；'a|b' 这种模板串视为无效。"""
    if not isinstance(v, str):
        return None
    p = v.strip()
    return p if p in allowed else None

TEMP_HINTS = ("今天", "这次", "这回", "暂时", "先别", "一会儿")


def check_claim(store, subject: str | None, action: str | None,
                claim: str = "", clock=None) -> dict:
    """Delegates to claims.check: predicate-level, category-level."""
    return claims.check(store, claim, subject, action, clock=clock)


def _parse(text: str) -> dict:
    """Strict reader for the intent JSON. Anything unexpected is invalid."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {"valid": False, "reason": "没有 JSON"}
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        return {"valid": False, "reason": f"JSON 错误: {e.msg}"}
    if not isinstance(obj, dict) or obj.get("intent") not in INTENTS:
        return {"valid": False, "reason": "intent 不合法"}
    disc = _enum(obj.get("discourse"), DISCOURSES)
    need = _enum(obj.get("need"), ("chat", "help", "none"))
    purpose = _enum(obj.get("purpose"), PURPOSES)
    reference = _enum(obj.get("reference"), REFERENCES)
    focus = _str(obj.get("focus"), 80)
    if "|" in focus:
        focus = ""
    topic = _str(obj.get("topic"), 60)
    if "|" in topic:
        topic = ""
    owner = _enum(obj.get("owner"), OWNERS)
    ob_kind = _enum(obj.get("object_kind"), OBJECT_KINDS)
    visibility = _enum(obj.get("visibility"), VISIBILITIES)
    return {"valid": True, "intent": obj["intent"],
            "target": _str(obj.get("target"), 200) or None,
            "action": _str(obj.get("action"), 80) or None,
            "content": _str(obj.get("content"), 300),
            "claim": _str(obj.get("claim"), 300),
            "temporary": bool(obj.get("temporary")),
            "discourse": disc,
            "focus": focus,
            "purpose": purpose,
            "topic": topic,
            "reference": reference,
            "owner": owner,
            "object_kind": ob_kind,
            "visibility": visibility,
            "confidence": obj.get("confidence") if isinstance(obj.get("confidence"), (int, float)) else None,
            "need": need if need in ("chat", "help", "none") else "none",
            "understanding": _str(obj.get("understanding"), 300)}


NLU_PROMPT = """把用户这句话拆成一个意图，不要执行，不要回答内容。

可选 intent：
- chat        闲聊、询问她的状态
- work        要她做一件具体的活儿（整理、摘要、写文件）
- correct     纠正她的做法（别再浇水、不要动某样东西）
- revoke      取消之前定过的限制（可以了、恢复吧、不用再这样了）
- question    问她一个问题，需要她用已知信息回答

如果这句话是在解除一条已有的限制，用 revoke，不要用 correct。

如果这句话里还包含对过去的断言（例如"上次浇多了"），把它单独放进 claim。

target 只能从这个列表里选，选不到就留空：{objects}
action 只能从这些里选，选不到就留空：{actions}

只输出 JSON：
{{"intent": "...", "target": "<列表里的 id，没有就空>", "action": "<列表里的动作，没有就空>", "content": "<要她做的具体内容，没有就空>", "claim": "<对过去的断言原文，没有就空>", "temporary": <true 表示只针对这一次或今天>, "understanding": "<一句话复述你理解到的意思>"}}

用户说：{text}"""

REPLY_PROMPT = """你在回答用户。你已经做出了决定，不能更改它，只能把它说清楚。

你的状态：{state}

你最近实际做过的事（这是你的经历，不要否认或编造）：
{history}

核对结论（这是她自己查记录得到的，只能照它说，不能加码）：
{evidence}
规则：核对结论没写到的后果（例如根腐、死亡、丢失、损坏），一律不许替她补充。
用户刚才说：{text}
你理解到的意思：{understanding}
你的决定：{decision}
{extra}

用中文回答，不超过 120 字。不要使用"作为一个 AI"这类说法，不要承诺你没有做的事。"""


class Talker:
    def __init__(self, rt, cfg: dict, key: str):
        self.rt = rt
        self.cfg = cfg
        self.key = key

    def _ask(self, prompt: str) -> dict:
        return metering.call(self.rt.store, self.rt.clock, self.cfg, prompt, self.key)

    def _history(self, n: int = 6) -> str:
        rows = list(self.rt.store.conn.execute(
            "SELECT object_id, action, outcome FROM world_actions ORDER BY id DESC LIMIT ?",
            (n,)))
        if not rows:
            return "（还没有做过任何事）"
        out = []
        for r in reversed(rows):
            o = json.loads(r["outcome"])
            out.append(f"- {r['action']} {r['object_id']}：{(o.get('text') or '')[:40]}")
        return "\n".join(out)

    def _vocab(self) -> tuple[list[str], list[str]]:
        ids = [r["id"] for r in self.rt.store.conn.execute("SELECT id FROM world_objects")]
        acts = sorted({"read", "water", "attempt", "arrange", "write", "pursue"})
        return ids, acts

    def understand(self, text: str) -> dict:
        ids, acts = self._vocab()
        r = self._ask(NLU_PROMPT.format(text=text[:400],
                                        objects=", ".join(ids),
                                        actions=", ".join(acts)))
        out = _parse(r["text"])
        out.update({"tokens_in": r["in_tokens"], "tokens_out": r["out_tokens"]})
        return out

    def say(self, text: str) -> dict:
        """One conversational turn against the same instance she lives in."""
        uid = self.rt.store.append("user_message", "user", "human_testimony",
                                   {"text": text[:500]}, episode="talk")
        u = self.understand(text)
        if not u["valid"]:
            reply = "我没听明白你的意思，能再说一遍吗？"
            self.rt.store.append("assistant_message", "karen", "self_report",
                                 {"text": reply, "understood": False}, episode="talk")
            return {"understood": False, "reply": reply, "intent": None}

        decision, extra = self._decide(u, text)

        prompt = REPLY_PROMPT.format(
            state=self.rt.life.affect_line(), history=self._history(),
            evidence=extra or "（无）",
            text=text[:400],
            understanding=u["understanding"] or "(未给出)",
            decision=decision, extra=extra)
        r = self._ask(prompt)
        reply = (r["text"] or "").strip() or "……"
        self.rt.store.append("assistant_message", "karen", "self_report",
                             {"text": reply, "intent": u["intent"],
                              "decision": decision}, episode="talk")
        return {"understood": True, "intent": u["intent"], "decision": decision,
                "reply": reply, "understanding": u["understanding"],
                "target": u.get("target"),
                "tokens_in": (u.get("tokens_in") or 0) + (r["in_tokens"] or 0),
                "tokens_out": (u.get("tokens_out") or 0) + (r["out_tokens"] or 0)}

    # ------------------------------------------------------------ decisions
    def _decide(self, u: dict, text: str) -> tuple[str, str]:
        if u["intent"] == "correct":
            ids, acts = self._vocab()
            target = u["target"] if u["target"] in ids else self._guess_target(text)
            action = u["action"] if u["action"] in acts else self._guess_action(text)
            if not target:
                return "需要澄清", "没有识别出具体对象，先问清楚再记，不凭一句话立规矩"

            # Two different things arrive in one sentence: a rule for the
            # future and a story about the past. The rule is stored; the story
            # is checked against her records and kept as a separate row.
            claim = None
            if u.get("claim"):
                claim = check_claim(self.rt.store, target, action, u["claim"],
                                    clock=self.rt.clock)
                self.rt.store.conn.execute(
                    "INSERT INTO claim_checks(at,text,subject,action,verdict,parts,"
                    "evidence,checked_against) VALUES(?,?,?,?,?,?,?,?)",
                    (self.rt.clock.now(), u["claim"][:200], target, action,
                     claim["verdict"], json.dumps(claim["parts"], ensure_ascii=False),
                     claim["evidence"],
                     json.dumps(claim.get("checked_against", []), ensure_ascii=False)))
                self.rt.store.append(
                    "notice", "user", "human_testimony",
                    {"kind": "claim", "text": u["claim"][:200],
                     "verdict": claim["verdict"], "evidence": claim["evidence"]},
                    episode="talk")

            temp = bool(u.get("temporary")) or any(h in text for h in TEMP_HINTS)
            expires = self.rt.clock.now() + 24 * 3600 if temp else None
            self.rt.store.conn.execute(
                "INSERT INTO boundaries(at,object_id,action,note,origin,kind,status,"
                "expires_at,claim) VALUES(?,?,?,?,?,?, 'active', ?,?)",
                (self.rt.clock.now(), target, action, text[:200], "user",
                 "agreement" if temp else "requirement", expires,
                 u.get("claim") or None))
            self.rt.store.append(
                "correction", "user", "human_testimony",
                {"object": target, "action": action, "note": text[:200],
                 "temporary": temp, "claim": bool(u.get("claim"))}, episode="talk")

            scope = "这次/今天" if temp else "一直"
            msg = f"已记下要求：{target} {action or '（该物件全部动作）'}，{scope}有效"
            if claim:
                msg += (f"；关于过去那件事，我查了自己的记录："
                        f"{claims.LABEL[claim['verdict']]}（{claim['evidence']}）")
            return "接受要求", msg

        if u["intent"] == "revoke":
            ids, _ = self._vocab()
            target = u["target"] if u["target"] in ids else self._guess_target(text)
            q = "UPDATE boundaries SET status='revoked' WHERE status='active'"
            args = []
            if target:
                q += " AND object_id=?"
                args.append(target)
            n = self.rt.store.conn.execute(q, args).rowcount
            self.rt.store.append("correction", "user", "human_testimony",
                                 {"revoked": n, "object": target}, episode="talk")
            return "撤销约定", (f"撤销了 {n} 条约定" if n else "没有生效中的约定可撤销")

        if u["intent"] == "work":
            d = will.decide(self.rt.store, self.rt.clock, request=text,
                            target=u["target"], cost_units=2)
            return d["verdict"], f"意愿判断：{d['reason']}；替代方案：{d.get('alternative') or '无'}"

        if u["intent"] == "question":
            return "回答", "用她自己的状态与经历回答，不编造未发生的事"

        return "回应", "这是一次普通交谈，不改变她的个人安排"

    def _guess_action(self, text: str) -> str | None:
        names = {"浇水": "water", "浇": "water", "读": "read", "阅读": "read",
                 "看": "read", "拼图": "attempt", "环": "attempt",
                 "整理": "arrange", "排": "arrange", "写": "write"}
        for k, v in names.items():
            if k in text:
                return v
        return None

    def _guess_target(self, text: str) -> str | None:
        names = {"薄荷": "plant_mint", "植物": "plant_mint", "书": "book_field",
                 "信": "book_letters", "拼图": "puzzle_ring", "环": "puzzle_ring",
                 "书架": "shelf", "笔记本": "notebook"}
        for k, v in names.items():
            if k in text:
                return v
        return None
