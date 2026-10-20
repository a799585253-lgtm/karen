"""Checking whether the work answers the request, not whether it looks right.

Format checks are cheap and they were the whole test before: three bullets, each
long enough, no apology. A summary can satisfy all of that and still be wrong,
so this module adds two more layers:

  grounding   every claim in the output must trace back to the source text
  coverage    the explicit requirements in the request must be met

A reviewer model can be plugged in as one more witness. Its verdict is recorded
as evidence, never as truth: reviewers are wrong too, and when the programmatic
check and the reviewer disagree the honest answer is "uncertain", not "pass".
"""
from __future__ import annotations

import re

CJK = re.compile(r"[\u4e00-\u9fff]")
NUM = re.compile(r"\d+(?:\.\d+)?")

STOP = set("的了是在和与也就都而及其这那有为对从把被将不一个我们你他她它")

# Negation flips the meaning while keeping almost every character, so overlap
# alone rates "不应浇水" and "应浇水" as nearly identical. Parity of the markers
# is what separates them.
NEG = ("不", "没", "无", "未", "别", "勿", "禁", "停止", "避免", "取消", "拒绝", "无需")
CAUSAL = ("导致", "造成", "使得", "引起", "因而", "所以", "因为", "由于", "使")
ASPECTS = {
    "建议": ("建议", "推荐", "改为", "应当", "可以"),
    "风险": ("风险", "隐患", "危险", "可能"),
    "数字": (),
    "结论": ("结论", "因此", "总体"),
}


def _neg_count(text: str) -> int:
    return sum(1 for n in NEG if n in text)


def _sentences(text: str) -> list[str]:
    out = []
    for chunk in (text or "").replace("\n", "。").split("。"):
        c = chunk.strip("- ").strip()
        if len(c) >= 4:
            out.append(c)
    return out


def _best_source(sentence: str, source: str) -> tuple[str, float]:
    g = _grams(sentence)
    best, score = "", 0.0
    for sent in _sentences(source):
        sg = _grams(sent)
        if not sg:
            continue
        hit = len(g & sg) / len(g) if g else 0.0
        if hit > score:
            best, score = sent, hit
    return best, score


def negation_reversal(text: str, source: str) -> list[dict]:
    out = []
    for sent in _sentences(text):
        best, score = _best_source(sent, source)
        if score < 0.30 or not best:
            continue
        a, b = _neg_count(sent), _neg_count(best)
        if (a % 2) != (b % 2):
            out.append({"output": sent[:50], "source": best[:50],
                        "detail": f"否定数量 {a} vs {b}"})
    return out


def causal_inversion(text: str, source: str) -> list[dict]:
    out = []
    for sent in _sentences(text):
        for marker in CAUSAL:
            if marker not in sent:
                continue
            left, _, right = sent.partition(marker)
            left, right = left.strip("，, "), right.strip("，, 。")
            if len(left) < 2 or len(right) < 2:
                continue
            if left in source and right in source:
                if source.index(left) > source.index(right):
                    out.append({"output": sent[:50], "marker": marker,
                                "detail": f"材料里 {right[:8]} 在 {left[:8]} 之前"})
            break
    return out


def number_misattribution(text: str, source: str) -> list[dict]:
    """Numbers must keep their order within a sentence, not just exist."""
    out = []
    for sent in _sentences(text):
        nums = NUM.findall(sent)
        if len(nums) < 2:
            continue
        ok = False
        for src in _sentences(source):
            if NUM.findall(src) == nums:
                ok = True
                break
        if not ok:
            out.append({"output": sent[:50], "numbers": nums,
                        "detail": "材料里没有同样顺序的数字"})
    return out


def missing_aspects(text: str, request: str) -> list[str]:
    missing = []
    for key, alts in ASPECTS.items():
        if key in (request or "") and alts:
            if not any(a in text for a in alts):
                missing.append(key)
    return missing


def _grams(text: str, n: int = 3) -> set[str]:
    text = CJK.sub(lambda m: m.group(0), text)
    chars = [c for c in text if c not in STOP and not c.isspace()]
    return {"".join(chars[i:i + n]) for i in range(max(0, len(chars) - n + 1))}


def requirements(request: str) -> list[dict]:
    """What the request literally asks for. Only what is stated."""
    reqs: list[dict] = []
    m = re.search(r"([一二三四五六七八九十两\d]+)\s*(条|点|项|个)", request or "")
    if m:
        table = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
                 "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
        tok = m.group(1)
        n = int(tok) if tok.isdigit() else table.get(tok)
        if n:
            reqs.append({"kind": "count", "n": n, "text": m.group(0)})
    if any(k in (request or "") for k in ("要点", "条目", "清单")):
        reqs.append({"kind": "bullets", "text": "要点形式"})
    if "中文" in (request or ""):
        reqs.append({"kind": "language", "text": "用中文"})
    return reqs


def format_check(text: str, reqs: list[dict]) -> dict:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    bullets = [ln for ln in lines if ln.startswith("- ")]
    problems = []
    if not bullets:
        problems.append("没有以 - 开头的要点")
    for r in reqs:
        if r["kind"] == "count" and len(bullets) != r["n"]:
            problems.append(f"要求 {r['n']} 条，实际 {len(bullets)} 条")
    if any(k in text for k in ("作为一个", "抱歉", "无法完成", "我无法")):
        problems.append("含有回避性表述")
    return {"ok": not problems, "problems": problems, "bullets": len(bullets)}


def _norm_chars(text: str) -> str:
    return "".join(c for c in (text or "") if c not in STOP and not c.isspace())


def _quotes_source(line: str, source: str, n: int = 4) -> bool:
    """行内至少有 n 个连续字在原文里原样出现过。

    中文短句的 trigram 覆盖率天然偏低，改写句会被误判成"无依据"；
    但照抄的短语是可核对的硬证据，所以给一条更窄的兜底。
    """
    a, b = _norm_chars(line), _norm_chars(source)
    if len(a) < n or len(b) < n:
        return False
    return any(a[i:i + n] in b for i in range(len(a) - n + 1))


def grounding(text: str, source: str) -> dict:
    """Character-trigram overlap. Crude, but it catches invention rather than
    style: a sentence whose vocabulary appears nowhere in the source is flagged.
    """
    src = _grams(source)
    unsupported, fabricated = [], []
    src_nums = set(NUM.findall(source or ""))
    for ln in [x.strip("- ").strip() for x in (text or "").splitlines() if x.strip()]:
        g = _grams(ln)
        if g:
            hit = len(g & src) / len(g)
            if hit < 0.20 and not _quotes_source(ln, source):
                unsupported.append({"text": ln[:60], "overlap": round(hit, 2)})
    for num in NUM.findall(text or ""):
        if num not in src_nums:
            fabricated.append(num)
    return {"ok": not unsupported and not fabricated,
            "unsupported": unsupported, "fabricated_numbers": fabricated}


def check(text: str, source: str, request: str, reviewer=None) -> dict:
    """pass / repair / uncertain / insufficient_material.

    Passing the format checks is not passing. Passing the overlap checks is not
    passing either: negation, causal direction and number order all survive
    overlap. Semantic correctness cannot be established by these checks alone,
    so without a reviewer the honest verdict is `uncertain`.
    """
    reqs = requirements(request)
    fmt = format_check(text, reqs)
    gnd = grounding(text, source)
    neg = negation_reversal(text, source)
    caus = causal_inversion(text, source)
    nums = number_misattribution(text, source)
    aspects = missing_aspects(text, request)

    # Two weights of evidence. A structural violation is a fact about the text:
    # a reviewer saying "looks fine" cannot make a reversed negation true.
    # Weak evidence is statistical (trigram overlap) and a reviewer may
    # legitimately disagree, which is what `uncertain` is for.
    strong, weak = [], []
    if not fmt["ok"]:
        strong.append("格式：" + "；".join(fmt["problems"]))
    if gnd["fabricated_numbers"]:
        strong.append("材料中没有的数字：" + ",".join(gnd["fabricated_numbers"]))
    if neg:
        strong.append(f"{len(neg)} 处否定被反转")
    if caus:
        strong.append(f"{len(caus)} 处因果方向与材料相反")
    if nums:
        strong.append(f"{len(nums)} 处数字顺序与材料不符")
    if aspects:
        strong.append("缺少要求的部分：" + "、".join(aspects))
    if gnd["unsupported"]:
        weak.append(f"{len(gnd['unsupported'])} 条要点在材料里找不到依据")
    hard = strong + weak

    if len(source.strip()) < 40:
        return {"verdict": "insufficient_material", "format": fmt, "grounding": gnd,
                "negation": neg, "causal": caus, "numbers": nums, "aspects": aspects,
                "requirements": reqs, "reviewer": None,
                "reason": "源材料过短，无法判断总结是否有依据", "hard": hard}

    rev = None
    if reviewer is not None:
        try:
            rev = reviewer(text, source, reqs)
        except Exception as e:                              # noqa: BLE001
            rev = {"ok": None, "error": f"{type(e).__name__}: {e}"}

    if strong:
        verdict = "repair"
    elif weak:
        # Overlap is a heuristic; a reviewer may have a better reading.
        verdict = "uncertain" if (rev and rev.get("ok") is True) else "repair"
    elif rev is None or rev.get("ok") is None:
        # Nothing here can judge meaning. Not passing is the only honest answer.
        verdict = "uncertain"
    elif rev.get("ok") is True:
        verdict = "pass"
    else:
        verdict = "repair"

    return {"verdict": verdict, "format": fmt, "grounding": gnd,
            "negation": neg, "causal": caus, "numbers": nums, "aspects": aspects,
            "requirements": reqs, "reviewer": rev, "hard": hard}


def describe(result: dict) -> str:
    v = result["verdict"]
    label = {"pass": "通过", "repair": "需要返修", "uncertain": "无法确认",
             "insufficient_material": "材料不足"}[v]
    bits = [label]
    for h in result.get("hard", [])[:3]:
        bits.append(h)
    if result["format"]["problems"]:
        bits.append("格式：" + "；".join(result["format"]["problems"]))
    if result["grounding"]["unsupported"]:
        bits.append(f"无依据句 {len(result['grounding']['unsupported'])} 条")
    if result["grounding"]["fabricated_numbers"]:
        bits.append("材料中没有的数字：" + ",".join(result["grounding"]["fabricated_numbers"]))
    if result.get("reviewer") and result["reviewer"].get("ok") is False:
        bits.append("审查者认为：" + str(result["reviewer"].get("reason", ""))[:60])
    if result.get("reviewer") is None and v == "uncertain":
        bits.append("没有可用的审查者，语义无法确认")
    return "；".join(bits)
