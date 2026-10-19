"""Checking a claim about the past against what she actually recorded.

The earlier version had one test: was the feedback score on this action
negative? That made over-watering and under-watering the same fact, because both
are "care went down". A score says how an action went; it does not say what
happened.

Each action now records an explicit outcome category (`water.excess`,
`water.helpful`, `read.new_page`, ...). A claim is checked against those
categories, the object, the action and the time window -- never against the sign
of a number.

Outcomes:
  supported      her records contain the asserted event
  contradicted   her records contain the opposite event
  insufficient   no record, no category, or the claim's polarity/time cannot be
                 pinned down. "No record" is never treated as disproof.
"""
from __future__ import annotations

import json

# Predicate -> the event it asserts. `code` means "a record with this category";
# `absence` means "no record of the action"; `unobservable` means her records
# have no variable for it at all.
PREDICATES = {
    "over_water": {
        "words": ("浇多", "浇水过量", "过量", "过度浇水", "水太多", "浇太多"),
        "kind": "code", "code": "water.excess", "label": "浇水过量",
    },
    "under_water": {
        "words": ("没浇", "没有浇", "没浇水", "忘了浇", "缺水", "没浇过"),
        "kind": "absence", "label": "没有浇水",
    },
    "root_rot": {
        "words": ("根腐", "烂根", "根都烂", "根烂", "浇烂", "烂了"),
        "kind": "unobservable", "label": "根腐",
    },
    "death": {
        "words": ("枯死", "死了", "养死", "死掉"),
        "kind": "unobservable", "label": "植物死亡",
    },
    "damage": {
        "words": ("撕了", "撕坏", "弄坏", "损坏", "摔坏", "弄丢", "丢失", "弄乱"),
        "kind": "unobservable", "label": "物件损坏或丢失",
    },
    "overwork": {
        "words": ("读太多", "看太多", "熬夜"),
        "kind": "unobservable", "label": "过度使用",
    },
}

NEGATORS = ("没有", "并没", "并未", "没", "未", "不", "无")
# "上次" scopes the claim to the most recent action; without it, any record in
# the window counts. Relative times we cannot align with her clock are refused.
RECENT = ("上次", "上一次", "刚才", "刚刚", "最近")
VAGUE_TIME = ("昨天", "前天", "上周", "上个月", "去年", "那天", "某天")
WINDOW_DAYS = 30


def _negated(text: str, word: str) -> bool:
    """Is this occurrence of `word` inside a negation?"""
    i = text.find(word)
    if i <= 0:
        return False
    return any(n in text[max(0, i - 4):i] for n in NEGATORS)


def parse(claim: str) -> list[dict]:
    """Predicates asserted, each with whether it was negated.

    "没有浇多" must not be read as "没有浇水": the absence words are only
    accepted when no degree word follows them.
    """
    claim = claim or ""
    out = []
    for key, spec in PREDICATES.items():
        for word in spec["words"]:
            i = claim.find(word)
            if i < 0:
                continue
            if key == "under_water":
                after = claim[i + len(word):i + len(word) + 1]
                if after in tuple("多少够透足满干"):
                    continue
            out.append({"key": key, "word": word, "negated": _negated(claim, word)})
            break
    return out


def _rows(store, subject: str, action: str | None, clock=None) -> list[dict]:
    since = (clock.now() - WINDOW_DAYS * 86400) if clock is not None else 0
    q = ("SELECT action, outcome, at, outcome_code FROM world_actions"
         " WHERE object_id=? AND at >= ?" + (" AND action=?" if action else "")
         + " ORDER BY at DESC, id DESC")
    args = [subject, since] + ([action] if action else [])
    return [dict(r) for r in store.conn.execute(q, args)]


def _code(row: dict) -> str | None:
    """Category from the column, falling back to the outcome JSON."""
    if row.get("outcome_code"):
        return row["outcome_code"]
    try:
        return (json.loads(row["outcome"]) or {}).get("code")
    except (json.JSONDecodeError, TypeError):
        return None


def check(store, claim: str, subject: str | None, action: str | None,
          clock=None) -> dict:
    if not subject:
        return {"verdict": "insufficient", "parts": [],
                "evidence": "没有识别出断言涉及的对象", "checked_against": []}

    if any(w in (claim or "") for w in VAGUE_TIME):
        return {"verdict": "insufficient", "parts": [],
                "evidence": "断言里的时间范围无法与她的记录对齐", "checked_against": []}

    preds = parse(claim)
    if not preds:
        return {"verdict": "insufficient", "parts": [],
                "evidence": "没有识别出可核对的断言内容，只有对象与动作",
                "checked_against": []}

    rows = _rows(store, subject, action, clock)
    if any(w in (claim or "") for w in RECENT):
        rows = rows[:1]
    codes = [_code(r) for r in rows]
    score_only = bool(rows) and all(c is None for c in codes)

    parts = []
    for p in preds:
        spec = PREDICATES[p["key"]]
        label = spec["label"] + ("（否定）" if p["negated"] else "")

        if spec["kind"] == "unobservable":
            parts.append({"predicate": p["key"], "label": label,
                          "verdict": "insufficient",
                          "why": f"她的记录里没有「{spec['label']}」这一项，"
                                 f"动作类别不足以判断这个后果"})
            continue

        if not rows:
            parts.append({"predicate": p["key"], "label": label,
                          "verdict": "insufficient",
                          "why": f"记录里没有对 {subject} 的相关动作，"
                                 f"没有记录不等于没有发生"})
            continue

        if score_only:
            parts.append({"predicate": p["key"], "label": label,
                          "verdict": "insufficient",
                          "why": "相关记录只有评分，没有结果类别，不能据此判断发生了什么"})
            continue

        if spec["kind"] == "absence":
            # A record of the action contradicts "did not do it"; absence of a
            # record proves nothing, so that branch never returns supported.
            parts.append({"predicate": p["key"], "label": label,
                          "verdict": "contradicted",
                          "why": f"记录里有 {len(rows)} 次该动作，与「没有做」相反"})
            continue

        hit = [c for c in codes if c == spec["code"]]
        if hit and not p["negated"]:
            parts.append({"predicate": p["key"], "label": label,
                          "verdict": "supported",
                          "why": f"记录里有 {len(hit)} 次「{spec['label']}」"})
        elif hit and p["negated"]:
            parts.append({"predicate": p["key"], "label": label,
                          "verdict": "contradicted",
                          "why": f"记录里有 {len(hit)} 次「{spec['label']}」，"
                                 f"与否定说法相反"})
        elif not hit and p["negated"]:
            seen = "、".join(sorted({c for c in codes if c}))
            parts.append({"predicate": p["key"], "label": label,
                          "verdict": "supported",
                          "why": f"记录里 {len(rows)} 次相关动作都不是"
                                 f"「{spec['label']}」（{seen}）"})
        else:
            seen = "、".join(sorted({c for c in codes if c}))
            parts.append({"predicate": p["key"], "label": label,
                          "verdict": "contradicted",
                          "why": f"记录里 {len(rows)} 次相关动作的结果是 {seen}，"
                                 f"不是「{spec['label']}」"})

    verdicts = [x["verdict"] for x in parts]
    if "contradicted" in verdicts:
        overall = "contradicted"
    elif set(verdicts) == {"supported"}:
        overall = "supported"
    else:
        # Anything not established is not confirmation, even if another part was.
        overall = "insufficient"

    return {"verdict": overall, "parts": parts,
            "evidence": "；".join(f"{p['label']}：{p['why']}" for p in parts),
            "checked_against": [{"action": r["action"], "code": _code(r),
                                 "at": r["at"]} for r in rows[:8]]}


LABEL = {"supported": "有记录支持", "contradicted": "与记录矛盾",
         "insufficient": "证据不足"}
