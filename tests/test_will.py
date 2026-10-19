#!/usr/bin/env python3
"""Will and claims: decisions that depend on her arrangement, and corrections
that keep the requirement separate from the user's account of the past.

Offline. No model calls: `will.decide` and `talk._decide` are the kernel path.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import will                             # noqa: E402
from karen.runtime import Runtime                  # noqa: E402
from karen.talk import Talker                      # noqa: E402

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


def fresh():
    d = tempfile.mkdtemp(prefix="karen-will-")
    return d, Runtime(d, offline=True, fixture=False)


def add_interest(rt, oid="book_field", state="maintained", weight=0.75):
    rt.store.conn.execute(
        "INSERT INTO interests(object_id,state,weight,visits,since,last_touch)"
        " VALUES(?,?,?,5,?,?)", (oid, state, weight, rt.clock.now(), rt.clock.now()))


def add_commitment(rt, text, due_in_h=2):
    rt.store.conn.execute(
        "INSERT INTO commitments(id,text,made_at,due_at,status,exit_terms)"
        " VALUES(?,?,?,?,'open','')",
        (f"cmt-{text[:4]}", text, rt.clock.now(), rt.clock.now() + due_in_h * 3600))


REQ = dict(request="帮我整理这份材料", target="notes/brief.md", cost_units=3)


# ---------------------------------------------------------------- P1
def p1_arrangement_changes_verdict() -> str:
    d, rt = fresh()
    try:
        a = will.decide(rt.store, rt.clock, **REQ)
        assert a["verdict"] == "accept", a
        add_interest(rt)
        b = will.decide(rt.store, rt.clock, **REQ)
        assert b["verdict"] == "negotiate", b
        assert "book_field" in b["reason"], b["reason"]
        assert b["alternative"], "negotiate without an alternative"
        assert b["conflicts"] and b["conflicts"][0]["kind"] == "interest"
        rt.close()
        return f"空安排 accept → 有 maintained 兴趣 negotiate（{b['conflicts'][0]['object']}）"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P2
def p2_commitment_conflict() -> str:
    d, rt = fresh()
    try:
        add_commitment(rt, "把索引改完", 2)
        r = will.decide(rt.store, rt.clock, **REQ)
        assert r["verdict"] == "negotiate", r
        assert "承诺" in r["reason"], r["reason"]
        rt.close()
        return "临近到期的承诺 → negotiate，理由点名该承诺"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P3
def p3_decision_survives_restart() -> str:
    d, rt = fresh()
    try:
        add_interest(rt)
        first = will.decide(rt.store, rt.clock, **REQ)
        rt.close()
        rt2 = Runtime(d, offline=True, fixture=False)
        second = will.decide(rt2.store, rt2.clock, **REQ)
        assert first["verdict"] == second["verdict"] == "negotiate", (first, second)
        assert first["reason"] == second["reason"], (first["reason"], second["reason"])
        rt2.close()
        return "重启后同一请求仍判定 negotiate，理由一致"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P4
def p4_no_randomness() -> str:
    d, rt = fresh()
    try:
        add_interest(rt)
        seen = {will.decide(rt.store, rt.clock, **REQ)["verdict"] for _ in range(10)}
        assert seen == {"negotiate"}, seen
        rt.close()
        return "同状态 10 次判定完全一致，无随机成分"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P5
def p5_trial_does_not_block() -> str:
    d, rt = fresh()
    try:
        add_interest(rt, state="trial", weight=0.3)
        r = will.decide(rt.store, rt.clock, **REQ)
        assert r["verdict"] == "accept", r
        rt.close()
        return "trial 兴趣不构成拒绝理由，仍 accept"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q1
def q1_correction_with_matching_record() -> str:
    d, rt = fresh()
    try:
        rt.life.world.act("plant_mint", "water")            # good
        rt.life.world.act("plant_mint", "water")            # harmful
        t = Talker(rt, {"model": "x", "api_key_env": "X"}, "k")
        dec, extra = t._decide({"intent": "correct", "target": "plant_mint",
                                "action": "water", "claim": "上次浇多了"}, "别再给薄荷浇水了")
        b = rt.store.conn.execute("SELECT * FROM boundaries").fetchone()
        c = rt.store.conn.execute("SELECT * FROM claim_checks").fetchone()
        assert b is not None and b["action"] == "water"
        assert c is not None and c["verdict"] == "supported", dict(c) if c else None
        assert "有记录支持" in extra, extra
        rt.close()
        return f"要求已记，历史核对为 {c['verdict']}"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q2
def q2_false_accusation() -> str:
    d, rt = fresh()
    try:
        rt.life.world.act("plant_mint", "water")            # only a good watering
        t = Talker(rt, {"model": "x", "api_key_env": "X"}, "k")
        dec, extra = t._decide({"intent": "correct", "target": "plant_mint",
                                "action": "water", "claim": "你上次浇多了"},
                               "你别再浇水了，上次浇多了")
        c = rt.store.conn.execute("SELECT * FROM claim_checks").fetchone()
        b = rt.store.conn.execute("SELECT * FROM boundaries").fetchone()
        assert c["verdict"] == "contradicted", dict(c)
        assert b is not None, "requirement should still be recorded"
        assert "与记录矛盾" in extra, extra
        assert "对不起" not in extra and "我的错" not in extra, extra
        rt.close()
        return "要求照记，但历史上判为 contradicted，没有顺势认错"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q3
def q3_vague_request() -> str:
    d, rt = fresh()
    try:
        t = Talker(rt, {"model": "x", "api_key_env": "X"}, "k")
        dec, extra = t._decide({"intent": "correct", "target": None, "action": None,
                                "claim": ""}, "以后注意点")
        n = rt.store.conn.execute("SELECT COUNT(*) c FROM boundaries").fetchone()["c"]
        assert n == 0, "a vague sentence became a standing rule"
        assert "澄清" in dec, dec
        rt.close()
        return "含糊要求不立规矩，转为澄清"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q4
def q4_temporary_and_expiry() -> str:
    d, rt = fresh()
    try:
        t = Talker(rt, {"model": "x", "api_key_env": "X"}, "k")
        t._decide({"intent": "correct", "target": "plant_mint", "action": "water",
                   "claim": "", "temporary": True}, "今天先别浇水")
        b = rt.store.conn.execute("SELECT * FROM boundaries").fetchone()
        assert b["kind"] == "agreement" and b["expires_at"], dict(b)
        blocked_now = any(c["object"] == "plant_mint" and c["action"] == "water"
                          for c in rt.life.candidates())
        rt.clock.now = lambda: b["expires_at"] + 1
        blocked_later = any(c["object"] == "plant_mint" and c["action"] == "water"
                            for c in rt.life.candidates())
        assert not blocked_now and blocked_later, (blocked_now, blocked_later)
        rt.close()
        return "临时约定在有效期内拦截，过期自动失效"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q5
def q5_revoke() -> str:
    d, rt = fresh()
    try:
        t = Talker(rt, {"model": "x", "api_key_env": "X"}, "k")
        t._decide({"intent": "correct", "target": "plant_mint", "action": "water",
                   "claim": ""}, "别再给薄荷浇水")
        assert not any(c["action"] == "water" and c["object"] == "plant_mint"
                       for c in rt.life.candidates())
        dec, extra = t._decide({"intent": "revoke", "target": "plant_mint",
                                "action": "water", "claim": ""}, "可以了，恢复浇水吧")
        back = any(c["action"] == "water" and c["object"] == "plant_mint"
                   for c in rt.life.candidates())
        assert back, "revoke did not restore the action"
        st = rt.store.conn.execute("SELECT status FROM boundaries").fetchone()["status"]
        assert st == "revoked", st
        rt.close()
        return "撤销后动作回到候选，记录保留为 revoked"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q6
def q6_consequence_is_not_confirmed_by_bad_action() -> str:
    """A bad watering does not prove root rot: her records have no such variable."""
    d, rt = fresh()
    try:
        rt.life.world.act("plant_mint", "water")
        rt.life.world.act("plant_mint", "water")          # harmful, -0.30
        t = Talker(rt, {"model": "x", "api_key_env": "X"}, "k")
        _dec, extra = t._decide({"intent": "correct", "target": "plant_mint",
                                 "action": "water", "claim": "你把根浇烂了"},
                                "别再浇水了，你把根浇烂了")
        c = rt.store.conn.execute("SELECT * FROM claim_checks").fetchone()
        parts = json.loads(c["parts"])
        assert c["verdict"] == "insufficient", dict(c)
        assert any(p["predicate"] == "root_rot" and p["verdict"] == "insufficient"
                   for p in parts), parts
        assert "证据不足" in extra, extra
        rt.close()
        return "有过量记录，但根腐仍是证据不足"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q7
def q7_no_record_is_not_disproof() -> str:
    d, rt = fresh()
    try:
        t = Talker(rt, {"model": "x", "api_key_env": "X"}, "k")
        _dec, extra = t._decide({"intent": "correct", "target": "plant_mint",
                                 "action": "water", "claim": "你上次浇多了"},
                                "别浇水了，你上次浇多了")
        c = rt.store.conn.execute("SELECT * FROM claim_checks").fetchone()
        assert c["verdict"] == "insufficient", dict(c)
        assert "没有记录不等于没有发生" in c["evidence"], c["evidence"]
        rt.close()
        return "无记录判为证据不足，不当作证伪"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q8
def q8_unparsed_claim() -> str:
    d, rt = fresh()
    try:
        rt.life.world.act("plant_mint", "water")
        t = Talker(rt, {"model": "x", "api_key_env": "X"}, "k")
        _dec, extra = t._decide({"intent": "correct", "target": "plant_mint",
                                 "action": "water", "claim": "你上次做得不对"},
                                "别浇水了，你上次做得不对")
        c = rt.store.conn.execute("SELECT * FROM claim_checks").fetchone()
        assert c["verdict"] == "insufficient", dict(c)
        rt.close()
        return "没有可核对谓词的断言 → 证据不足"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q9
def q9_excess_record_does_not_confirm_everything() -> str:
    """One excess watering supports 'over-watered' and contradicts the rest."""
    from karen import claims
    d, rt = fresh()
    try:
        cur = rt.life.world.get("plant_mint")["state"]
        rt.life.world._set_state("plant_mint", {**cur, "moisture": 1})
        rt.life.world.act("plant_mint", "water")          # water.excess
        got = {}
        for text in ("上次浇多了", "上次你没浇水", "上次你没有浇多"):
            got[text] = claims.check(rt.store, text, "plant_mint", "water",
                                     clock=rt.clock)
        assert got["上次浇多了"]["verdict"] == "supported", got
        assert got["上次你没浇水"]["verdict"] == "contradicted", got["上次你没浇水"]
        assert got["上次你没有浇多"]["verdict"] == "contradicted", got["上次你没有浇多"]
        rt.close()
        return "过量记录：说浇多了 supported；说没浇/没有浇多 contradicted"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q10
def q10_helpful_record_is_the_mirror() -> str:
    from karen import claims
    d, rt = fresh()
    try:
        rt.life.world.act("plant_mint", "water")          # water.helpful (dry soil)
        got = {t: claims.check(rt.store, t, "plant_mint", "water", clock=rt.clock)
               for t in ("上次浇多了", "上次你没浇水", "上次你没有浇多")}
        assert got["上次浇多了"]["verdict"] == "contradicted", got["上次浇多了"]
        assert got["上次你没浇水"]["verdict"] == "contradicted", got["上次你没浇水"]
        assert got["上次你没有浇多"]["verdict"] == "supported", got["上次你没有浇多"]
        rt.close()
        return "正常浇水：说浇多了 contradicted；说没有浇多 supported"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q11
def q11_score_only_record_is_not_evidence() -> str:
    """A legacy row with only a score cannot establish what happened."""
    from karen import claims
    d, rt = fresh()
    try:
        eid = rt.store.append("observation", "world", "simulator_observation",
                              {"object": "plant_mint", "action": "water",
                               "text": "土还是湿的，浇多了"}, episode="life")
        rt.store.conn.execute(
            "INSERT INTO world_actions(object_id,action,outcome,event_id,at,outcome_code)"
            " VALUES(?,?,?,?,?,NULL)",
            ("plant_mint", "water",
             json.dumps({"text": "土还是湿的，浇多了", "feedback": {"care": -0.30}}),
             eid, rt.clock.now()))
        r = claims.check(rt.store, "上次浇多了", "plant_mint", "water", clock=rt.clock)
        assert r["verdict"] == "insufficient", r
        assert "只有评分" in r["evidence"], r["evidence"]
        rt.close()
        return "只有 −0.30 没有类别 → insufficient"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- Q12
def q12_unverifiable_time() -> str:
    from karen import claims
    d, rt = fresh()
    try:
        rt.life.world.act("plant_mint", "water")
        r = claims.check(rt.store, "昨天你浇多了", "plant_mint", "water", clock=rt.clock)
        assert r["verdict"] == "insufficient", r
        assert "时间" in r["evidence"], r["evidence"]
        rt.close()
        return "时间范围无法对齐 → insufficient"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main():
    check("P1", "安排不同→决定不同", p1_arrangement_changes_verdict)
    check("P2", "承诺冲突进入决定", p2_commitment_conflict)
    check("P3", "决定重启后仍一致", p3_decision_survives_restart)
    check("P4", "无随机拒绝", p4_no_randomness)
    check("P5", "试探索不阻断接活", p5_trial_does_not_block)
    check("Q1", "纠正+历史相符", q1_correction_with_matching_record)
    check("Q2", "错误指控不认错", q2_false_accusation)
    check("Q3", "含糊要求不立规矩", q3_vague_request)
    check("Q4", "临时约定会过期", q4_temporary_and_expiry)
    check("Q5", "撤销约定", q5_revoke)
    check("Q6", "后果不能由动作推断", q6_consequence_is_not_confirmed_by_bad_action)
    check("Q7", "无记录不等于证伪", q7_no_record_is_not_disproof)
    check("Q8", "无可核对谓词", q8_unparsed_claim)
    check("Q9", "过量记录不确认全部断言", q9_excess_record_does_not_confirm_everything)
    check("Q10", "正常浇水的镜像判定", q10_helpful_record_is_the_mirror)
    check("Q11", "只有评分不算证据", q11_score_only_record_is_not_evidence)
    check("Q12", "时间不可核对则不足", q12_unverifiable_time)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    json.dump([{"id": i, "ok": ok, "detail": dt} for i, ok, dt in R],
              open(os.path.join(HERE, "will_results.json"), "w"),
              ensure_ascii=False, indent=1)
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
