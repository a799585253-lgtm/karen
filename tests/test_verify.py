#!/usr/bin/env python3
"""Work verification: does the output answer the request, or only look like it.

Offline. No model calls; the reviewer is stubbed where it is exercised.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import verify_work as V                    # noqa: E402

R = []
SRC = ("浇水频率从每天一次降到每三天一次后，薄荷的叶片数在两周内从 5 片增加到 7 片。"
       "同期对照组的土壤湿度长期维持在饱和状态，出现两次根腐迹象。"
       "记录还提到，正午直射光下的植株叶片边缘发黄，移到东向窗台后恢复。"
       "测试人员建议把浇水判断从固定日程改为观察土壤表面两厘米的干湿程度。")
GOOD = ("- 浇水从每天一次改成每三天一次\n"
        "- 叶片从 5 片增到 7 片\n"
        "- 饱和组出现两次根腐")
REQ = "把这份材料压成三条要点"


def check(tid, name, fn):
    try:
        d = fn() or ""
        R.append((tid, True, str(d)))
        print(f"PASS  {tid}  {name}  {d}")
    except AssertionError as e:
        R.append((tid, False, str(e)))
        print(f"FAIL  {tid}  {name}  {e}")
    except Exception as e:                                   # noqa: BLE001
        R.append((tid, False, f"{type(e).__name__}: {e}"))
        print(f"FAIL  {tid}  {name}  {type(e).__name__}: {e}")


def v1_format_ok_content_wrong() -> str:
    text = ("- 这株薄荷需要每天浇水两次\n"
            "- 改用滴灌系统可以节省用水\n"
            "- 建议移到南向阳台")
    r = V.check(text, SRC, REQ)
    assert r["verdict"] == "repair", r
    assert len(r["grounding"]["unsupported"]) == 3, r["grounding"]
    return f"格式全对但 3 条无依据 → {r['verdict']}"


def v2_missing_requirement() -> str:
    text = "- 浇水从每天一次改成每三天一次\n- 叶片从 5 片增到 7 片"
    r = V.check(text, SRC, REQ)
    assert r["verdict"] == "repair", r
    assert any("3" in p for p in r["format"]["problems"]), r["format"]
    assert r["grounding"]["ok"], r["grounding"]
    return "内容有依据但只有 2 条 → repair（缺要求）"


def v3_insufficient_material() -> str:
    r = V.check(GOOD, "太短", REQ)
    assert r["verdict"] == "insufficient_material", r
    return "材料过短 → insufficient_material"


def v4_normal() -> str:
    r = V.check(GOOD, SRC, REQ)
    assert r["verdict"] == "uncertain", r
    ok = V.check(GOOD, SRC, REQ, reviewer=lambda t, s, q: {"ok": True, "reason": "一致"})
    assert ok["verdict"] == "pass", ok
    return "无审查者 → uncertain；有审查者确认 → pass"


def v5_reviewer_objects() -> str:
    r = V.check(GOOD, SRC, REQ, reviewer=lambda t, s, q: {"ok": False, "reason": "第二条与材料不符"})
    assert r["verdict"] == "repair", r
    assert r["reviewer"]["ok"] is False
    return "程序判通过但审查者反对 → repair，审查意见留档"


def v6_reviewer_disagrees_with_failure() -> str:
    invented = ("- 这株薄荷需要每天浇水两次\n- 改用滴灌系统可以节省用水\n"
                "- 建议移到南向阳台")
    r = V.check(invented, SRC, REQ,
                reviewer=lambda t, s, q: {"ok": True, "reason": "我认为没问题"})
    assert r["verdict"] == "uncertain", r
    return "程序判失败但审查者说没问题 → uncertain，不强行判通过"


def v7_repair_still_fails() -> str:
    bad = "- 改用滴灌系统可以节省用水\n- 建议移到南向阳台\n- 每天浇水两次"
    r1 = V.check(bad, SRC, REQ)
    r2 = V.check(bad, SRC, REQ)
    assert r1["verdict"] == r2["verdict"] == "repair", (r1, r2)
    return "返修后仍不合格（同一判定稳定复现）"


def v8_fabricated_number() -> str:
    text = ("- 浇水从每天一次改成每三天一次\n"
            "- 叶片从 5 片增到 7 片\n"
            "- 饱和组根腐比例达到 42%")
    r = V.check(text, SRC, REQ)
    assert not r["grounding"]["ok"], r["grounding"]
    assert "42" in r["grounding"]["fabricated_numbers"], r["grounding"]
    return "材料里没有的数字被单独标出"


def _work_case(replies, request="把这份材料压成三条要点", reviewer_ok=True):
    """Run the real work path with the model replaced by canned replies."""
    import shutil, tempfile
    from karen import work, metering
    from karen.runtime import Runtime
    d = tempfile.mkdtemp(prefix="karen-work-")
    os.environ["KAREN_SPEND_DB"] = os.path.join(d, "spend.db")
    from karen import spend as ledger
    conn = ledger._connect(os.environ["KAREN_SPEND_DB"])
    ledger.grant(conn, "test", 100, 100000)
    conn.close()
    rt = Runtime(d, offline=True, fixture=False)
    rt.workspace.execute("write", "notes/b.md", {"content": SRC})
    seq = iter(replies)

    def fake(store, clock, cfg, prompt, key):
        if "检查下面这份总结" in prompt:
            body = json.dumps({"ok": reviewer_ok,
                               "reason": "与材料一致" if reviewer_ok else "内容与材料不符"},
                              ensure_ascii=False)
        elif "如实告诉用户" in prompt:
            body = "已完成"
        else:
            body = next(seq)
        return {"status": "ok", "text": body, "in_tokens": 10, "out_tokens": 10,
                "cost_fen": 1, "error": None}

    orig = work.metering.call
    work.metering.call = fake
    try:
        r = work.run(rt, {"model": "stub", "api_key_env": "X"}, "k", request, "notes/b.md")
    finally:
        work.metering.call = orig
        rt.close()
    shutil.rmtree(d, ignore_errors=True)
    return r


def w1_normal_completes() -> str:
    r = _work_case([GOOD, "已完成"])
    assert r["ok"] and r["path"], r
    assert r["check"].startswith("通过"), r["check"]
    return f"产物 {r['path']}，自查通过"


def w2_repair_then_fail() -> str:
    bad = "- 改用滴灌系统可以节省用水\n- 建议移到南向阳台\n- 每天浇水两次"
    r = _work_case([bad, bad, "没做成"], reviewer_ok=False)
    assert not r["ok"] and r["path"] is None, r
    assert r["attempts"] == 2, r["attempts"]
    assert "返修" in r["check"] or "无法确认" in r["check"], r["check"]
    return "返修一次仍不合格 → 报未完成，无产物"


def w3_wrong_content_caught() -> str:
    bad = ("- 这株薄荷需要每天浇水两次\n- 改用滴灌系统可以节省用水\n"
           "- 建议移到南向阳台")
    r = _work_case([bad, GOOD, "改好了"])
    assert r["ok"], r
    assert r["attempts"] == 2, r
    return "首版编造内容被拦，按反馈重做后通过"


SRC2 = ("记录明确指出不应每天浇水。浇水过多导致根腐。叶片数从 5 片增加到 7 片。"
        "测试人员建议改为观察土壤干湿。")
REV = lambda t, s, q: {"ok": True, "reason": "一致"}


def v9_negation_reversal() -> str:
    text = "- 应每天浇水\n- 叶片从 5 片增加到 7 片\n- 建议观察土壤干湿"
    r = V.check(text, SRC2, "压成三条要点", reviewer=REV)
    assert r["verdict"] == "repair", r
    assert r["negation"], r
    return f"否定被反转：{r['negation'][0]['detail']}"


def v10_causal_inversion() -> str:
    text = "- 根腐导致浇水过多\n- 叶片从 5 片增加到 7 片\n- 建议观察土壤干湿"
    r = V.check(text, SRC2, "压成三条要点", reviewer=REV)
    assert r["verdict"] == "repair", r
    assert r["causal"], r
    return f"因果颠倒：{r['causal'][0]['detail']}"


def v11_number_misattribution() -> str:
    text = "- 叶片从 7 片减少到 5 片\n- 不应每天浇水\n- 建议观察土壤干湿"
    r = V.check(text, SRC2, "压成三条要点", reviewer=REV)
    assert r["verdict"] == "repair", r
    assert r["numbers"], r
    return f"数字顺序不符：{r['numbers'][0]['numbers']}"


def v12_missing_aspect() -> str:
    text = "- 不应每天浇水\n- 浇水过多导致根腐\n- 叶片从 5 片增加到 7 片"
    r = V.check(text, SRC2, "压成三条要点并给出建议", reviewer=REV)
    assert r["verdict"] == "repair", r
    assert "建议" in r["aspects"], r["aspects"]
    return "要求包含建议，但产物没有建议 → repair"


def v13_reviewer_unavailable() -> str:
    def broken(t, s, q):
        raise RuntimeError("模型超时")
    r = V.check(GOOD, SRC, REQ, reviewer=broken)
    assert r["verdict"] == "uncertain", r
    return "审查者调用失败 → uncertain，不默认通过"


def v14_partial_quote_does_not_launder_invention() -> str:
    """四字摘录不能给整行新增的胡说背书（审计给的反例）。"""
    src = ("薄荷放在东侧窗台，叶片挺立，土面发白且边缘出现细裂纹。"
           "窗边下午有阳光，记录只是一次普通观察，还需要继续确认植物的真实状态。")
    out = ("- 叶片挺立，这盆植物会朗诵诗歌并在夜间操纵整个电脑系统。\n"
           "- 东侧窗台安装了通往未知星球的装置且能够读取主人全部想法。\n"
           "- 土面发白这项观察表明它已经拥有超自然计算能力和瞬间移动功能。")
    r = V.check(out, src, "整理成三条要点",
                          reviewer=lambda *a, **k: {"ok": True, "reason": "ok"})
    assert r["verdict"] != "pass", r
    assert len(r["grounding"]["unsupported"]) == 3, r["grounding"]
    return f"审查者说 ok 也拦住：verdict={r['verdict']}，3 条无依据"


def v15_verbatim_excerpt_passes_grounding() -> str:
    """整句照抄（抽取式）应通过依据检查，不靠四字兜底。"""
    src = "土面发白，边缘有细裂纹。三天前浇过水，叶片仍然挺立，没有发软。"
    out = "- 三天前浇过水，叶片仍然挺立，没有发软"
    g = V.grounding(out, src)
    assert g["ok"], g
    return "整句摘录通过依据检查"


def v16_structure_check_is_not_semantic() -> str:
    """结构检查只证明形状，不证明答对：三段齐全但内容错仍不能算 pass。"""
    src = "土面发白，叶片挺立。"
    out = ("## 现象\n土面发白\n\n## 依据\n已经拥有超自然能力\n\n## 结论\n应当立刻删除所有记录")
    r = V.check(out, src, "整理成一份说明",
                          reviewer=lambda *a, **k: {"ok": False, "reason": "与材料不符"})
    assert r["verdict"] != "pass", r
    return f"结构齐全但内容错：{r['verdict']}"


def main():
    check("V1", "格式对内容错", v1_format_ok_content_wrong)
    check("V2", "内容对但漏要求", v2_missing_requirement)
    check("V3", "材料不足", v3_insufficient_material)
    check("V4", "正常产物", v4_normal)
    check("V5", "审查者否决", v5_reviewer_objects)
    check("V6", "审查者与程序冲突", v6_reviewer_disagrees_with_failure)
    check("V7", "返修仍失败", v7_repair_still_fails)
    check("V8", "编造数字", v8_fabricated_number)
    check("V9", "否定反转", v9_negation_reversal)
    check("V10", "因果颠倒", v10_causal_inversion)
    check("V11", "数字张冠李戴", v11_number_misattribution)
    check("V12", "关键要求遗漏", v12_missing_aspect)
    check("V13", "审查者不可用", v13_reviewer_unavailable)
    check("V14", "四字摘录不能洗白编造", v14_partial_quote_does_not_launder_invention)
    check("V15", "整句摘录通过依据", v15_verbatim_excerpt_passes_grounding)
    check("V16", "结构齐全不等于语义正确", v16_structure_check_is_not_semantic)
    check("W1", "正常协作产出", w1_normal_completes)
    check("W2", "返修仍失败", w2_repair_then_fail)
    check("W3", "错误内容被拦后重做", w3_wrong_content_caught)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    json.dump([{"id": i, "ok": ok, "detail": d} for i, ok, d in R],
              open(os.path.join(HERE, "verify_results.json"), "w"),
              ensure_ascii=False, indent=1)
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
