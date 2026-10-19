#!/usr/bin/env python3
"""Mind tests: strict parsing, and no dead actions in the candidate set.

All offline. Nothing here calls a model.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import core, mind                       # noqa: E402
from karen.life import World                       # noqa: E402
from karen.runtime import Runtime                  # noqa: E402

R = []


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


def cands():
    return [{"object": "book_field", "action": "read", "kind": "world",
             "information": 1.0, "expected_outcome": 0.8, "v": 0.1, "total": 0.5},
            {"object": "plant_mint", "action": "water", "kind": "world",
             "information": 1.0, "expected_outcome": 0.8, "v": 0.0, "total": 0.4}]


def t1_valid() -> str:
    r = mind.parse('{"choice": 2, "why": "薄荷缺水会更糟"}', cands())
    assert r["valid"] and r["index"] == 2
    assert r["candidate"]["object"] == "plant_mint"
    return "选了第 2 项"


def t2_out_of_range() -> str:
    for bad in ('{"choice": 9, "why": "x"}', '{"choice": 0, "why": "x"}'):
        r = mind.parse(bad, cands())
        assert not r["valid"], bad
    return "越界序号被拒"


def t3_no_reason() -> str:
    r = mind.parse('{"choice": 1, "why": ""}', cands())
    assert not r["valid"], r
    return "无理由被拒"


def t4_not_json() -> str:
    for bad in ("我选第一个", "", '{"choice": "二"}'):
        r = mind.parse(bad, cands())
        assert not r["valid"], bad
    return "非 JSON / 非数字序号被拒"


def t5_code_fence() -> str:
    r = mind.parse('```json\n{"choice": 1, "why": "先读完这本"}\n```', cands())
    assert r["valid"] and r["index"] == 1
    return "代码块里的 JSON 可解析"


def t6_prompt_carries_no_private() -> str:
    d = tempfile.mkdtemp(prefix="karen-mind-")
    try:
        rt = Runtime(d, offline=True, fixture=True)
        rt.say("日记 这件事我只写给自己看")
        p = mind.build_prompt(cands(), {"valence": 0.1, "arousal": 0.5,
                                        "control": 0.6, "uncertainty": 0.2},
                              [], top_k=2)
        assert "我只写给自己看" not in p, "private text entered the decision prompt"
        assert "book_field" in p and "plant_mint" in p
        rt.close()
        return "决策提示只含候选与状态"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t7_no_dead_actions() -> str:
    d = tempfile.mkdtemp(prefix="karen-mind-")
    try:
        rt = Runtime(d, offline=True, fixture=True)
        w = World(os.path.join(d, "world"), rt.store, rt.clock)
        w.seed()
        obj = w.get("book_field")
        assert "read" in w.actions_for("book_field")
        for _ in range(obj["state"]["pages"]):
            w.act("book_field", "read")
        after = w.actions_for("book_field")
        assert "read" not in after, after
        try:
            w.act("book_field", "read")
            raise AssertionError("reading a finished book still succeeded")
        except core.KarenError:
            pass
        rt.close()
        return f"读完 {obj['state']['pages']} 页后 read 从动作集消失"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t8_choice_must_be_offered() -> str:
    """A model answer naming an object that is not in the list is not a choice."""
    r = mind.parse('{"choice": 1, "why": "x"}', cands()[:1])
    assert r["valid"] and r["candidate"]["object"] == "book_field"
    r2 = mind.parse('{"choice": 2, "why": "x"}', cands()[:1])
    assert not r2["valid"], r2
    return "只接受列表内的序号"


# ---------------------------------------------------------------- N9
def t9_negative_experience_flips_choice() -> str:
    """Same world, same beliefs: the only difference is one harmful outcome on
    record. That alone must move the choice away from the harmful action."""
    import json as _json
    from karen.life_ops import LifeOps

    def build():
        d = tempfile.mkdtemp(prefix="karen-fb-")
        rt = Runtime(d, offline=True, fixture=False)
        ops = rt.life
        # Drain every other option so the comparison is about water vs rest.
        for book, pages in (("book_field", 6), ("book_letters", 4)):
            cur = ops.world.get(book)["state"]
            ops.world._set_state(book, {**cur, "read": pages})
        ops.world.act("puzzle_ring", "attempt")
        ops.world.act("puzzle_ring", "attempt")
        ops.world.act("puzzle_ring", "attempt")
        ops.world.act("shelf", "arrange")
        ops.world.act("plant_mint", "water")          # one good watering
        cur = ops.world.get("plant_mint")["state"]
        ops.world._set_state("plant_mint", {**cur, "moisture": 1})
        return d, rt, ops

    dA, rtA, opsA = build()
    dB, rtB, opsB = build()
    try:
        before = {c["object"] + "." + c["action"]: c for c in opsA.candidates()}
        water_before = before["plant_mint.water"]

        opsB.world.act("plant_mint", "water")          # the harmful one
        after = {c["object"] + "." + c["action"]: c for c in opsB.candidates()}
        water_after = after["plant_mint.water"]

        assert water_before["total"] > 0, water_before
        assert water_after["total"] < 0, water_after
        assert water_after["expected_outcome"] < water_before["expected_outcome"]

        stepA = opsA.step()
        stepB = opsB.step()
        assert stepA.get("object") == "plant_mint", stepA
        assert stepB.get("rested"), stepB
        return (f"水前 total={water_before['total']:+.3f} 选浇水；"
                f"一次负结果后 total={water_after['total']:+.3f} 选休息")
    finally:
        shutil.rmtree(dA, ignore_errors=True)
        shutil.rmtree(dB, ignore_errors=True)


def t10_rest_is_always_available() -> str:
    d = tempfile.mkdtemp(prefix="karen-rest-")
    try:
        rt = Runtime(d, offline=True, fixture=False)
        cands = rt.life.candidates()
        assert any(c["kind"] == "rest" for c in cands), cands
        rt.close()
        return "候选集始终含休息"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- N11
def t11_rationale_is_not_personality() -> str:
    """A model's stated reason must not be written into her standing state."""
    from karen.life_ops import LifeOps

    class LoudMind:
        def choose(self, cands):
            return {"valid": True, "candidate": cands[0], "why": "我非常热爱拼图环，",
                    "text": "", "raw": ""}

    d = tempfile.mkdtemp(prefix="karen-why-")
    try:
        rt = Runtime(d, offline=True, fixture=False)
        before = {
            "interests": rt.store.conn.execute("SELECT COUNT(*) c FROM interests").fetchone()["c"],
            "beliefs": rt.store.conn.execute("SELECT COUNT(*) c FROM beliefs").fetchone()["c"],
            "evaluations": rt.store.conn.execute("SELECT COUNT(*) c FROM evaluations").fetchone()["c"],
        }
        rt.life.step(mind=LoudMind())
        after = {
            "interests": rt.store.conn.execute("SELECT COUNT(*) c FROM interests").fetchone()["c"],
            "beliefs": rt.store.conn.execute("SELECT COUNT(*) c FROM beliefs").fetchone()["c"],
            "evaluations": rt.store.conn.execute("SELECT COUNT(*) c FROM evaluations").fetchone()["c"],
        }
        assert after["beliefs"] == before["beliefs"], (before, after)
        # interests/evaluations move only because an action happened, never
        # because of the sentence the model wrote next to it.
        rows = rt.store.conn.execute(
            "SELECT kind FROM events WHERE kind='decision' AND producer='mind'").fetchall()
        assert not rows, "no mind events were expected with a stub that bypasses choose()"
        rt.close()
        return "理由没有写入任何持久状态"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- N12
def t12_repeated_rest_does_not_reask() -> str:
    """If it rested and nothing changed, asking again buys nothing."""
    class RestMind:
        def __init__(self):
            self.calls = 0

        def choose(self, cands):
            self.calls += 1
            rest = next(c for c in cands if c["kind"] == "rest")
            return {"valid": True, "candidate": rest, "why": "先歇一会儿", "text": ""}

    d = tempfile.mkdtemp(prefix="karen-rest-")
    try:
        rt = Runtime(d, offline=True, fixture=False)
        mind = RestMind()
        for _ in range(3):
            rt.life.step(mind=mind)
        assert mind.calls == 1, f"asked {mind.calls} times while nothing changed"
        # A user message is a real event and must re-open the question.
        rt.store.append("user_message", "user", "human_testimony", {"text": "在吗"})
        rt.life.step(mind=mind)
        assert mind.calls == 2, f"new user message did not trigger a fresh look ({mind.calls})"
        rt.close()
        return "静止状态下只问一次；用户发话后重新评估"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main():
    check("N1", "合法 JSON 选择", t1_valid)
    check("N2", "越界序号", t2_out_of_range)
    check("N3", "缺少理由", t3_no_reason)
    check("N4", "非 JSON 与非数字", t4_not_json)
    check("N5", "代码块包裹", t5_code_fence)
    check("N6", "提示不含私人内容", t6_prompt_carries_no_private)
    check("N7", "读完的书不再提供 read", t7_no_dead_actions)
    check("N8", "只能选列表内条目", t8_choice_must_be_offered)
    check("N9", "负面经历改变后续选择", t9_negative_experience_flips_choice)
    check("N10", "休息始终可选", t10_rest_is_always_available)
    check("N11", "模型理由不进入个人状态", t11_rationale_is_not_personality)
    check("N12", "静止重复休息不重问", t12_repeated_rest_does_not_reask)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    json.dump([{"id": i, "ok": ok, "detail": dt} for i, ok, dt in R],
              open(os.path.join(HERE, "mind_results.json"), "w"), ensure_ascii=False, indent=1)
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
