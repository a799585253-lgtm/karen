#!/usr/bin/env python3
"""P2/P3 subsystem tests: evaluation, affect, interests, will, privacy,
delegation, jobs, migration.

Each check is behavioural: it performs the thing and reads the result from the
database or the filesystem, not from a return value the code chose to give.

Run:  PYTHONPATH=src python3 tests/test_life.py
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import autonomy, core, life, selfstate, will          # noqa: E402

from karen.runtime import Runtime                                 # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(tid: str, name: str, fn) -> None:
    try:
        detail = fn() or ""
        RESULTS.append((f"{tid} {name}", True, str(detail)))
        print(f"PASS  {tid}  {name}  {detail}")
    except AssertionError as e:
        RESULTS.append((f"{tid} {name}", False, str(e)))
        print(f"FAIL  {tid}  {name}  {e}")
    except Exception as e:                                        # noqa: BLE001
        RESULTS.append((f"{tid} {name}", False, f"{type(e).__name__}: {e}"))
        print(f"FAIL  {tid}  {name}  {type(e).__name__}: {e}")
        traceback.print_exc()


def fresh(fixture: bool = True) -> tuple[str, Runtime]:
    d = tempfile.mkdtemp(prefix="karen-life-")
    return d, Runtime(d, offline=True, fixture=fixture)


def teardown(d: str) -> None:
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- V1
def v1_worked_example() -> str:
    """The exact numbers from the contract: A 0.04 -> 0.078, B 0.01 -> 0.0195."""
    d, rt = fresh(fixture=False)
    try:
        s = rt.store
        a1 = selfstate.record_cluster(s, "A", "curiosity", [1], 0.8, clock=rt.clock)
        a2 = selfstate.record_cluster(s, "A", "curiosity", [2], 0.8, clock=rt.clock)
        b1 = selfstate.record_cluster(s, "B", "curiosity", [3], 0.2, clock=rt.clock)
        b2 = selfstate.record_cluster(s, "B", "curiosity", [4], 0.2, clock=rt.clock)
        assert abs(a1["post"] - 0.04) < 1e-9, a1
        assert abs(a2["post"] - 0.078) < 1e-9, a2
        assert abs(b1["post"] - 0.01) < 1e-9, b1
        assert abs(b2["post"] - 0.0195) < 1e-9, b2
        return "A 0.04->0.078, B 0.01->0.0195 (matches spec)"
    finally:
        teardown(d)


def v1_retraction_recomputes() -> str:
    d, rt = fresh(fixture=False)
    try:
        s = rt.store
        c1 = selfstate.record_cluster(s, "A", "curiosity", [1], 0.8, clock=rt.clock)
        c2 = selfstate.record_cluster(s, "A", "curiosity", [2], 0.8, clock=rt.clock)
        assert abs(c2["post"] - 0.078) < 1e-9
        out = selfstate.revoke_cluster(s, c2["cluster"], clock=rt.clock)
        assert abs(out["value"] - 0.04) < 1e-9, out
        # the historical cluster row keeps what was believed at the time
        row = s.conn.execute("SELECT * FROM evidence_clusters WHERE id=?",
                             (c2["cluster"],)).fetchone()
        assert abs(row["post"] - 0.078) < 1e-9, "history was rewritten by the retraction"
        assert row["revoked"] == 1
        return "revoked -> 0.040, historical row unchanged"
    finally:
        teardown(d)


def v1_no_self_feedback() -> str:
    """A cluster with zero attribution, or one whose feedback is the object's own
    current value, must not move the value."""
    d, rt = fresh(fixture=False)
    try:
        s = rt.store
        selfstate.record_cluster(s, "A", "order", [1], 0.8, clock=rt.clock)
        v, _ = selfstate.get_value(s, "A", "order")
        before = v
        r = selfstate.record_cluster(s, "A", "order", [2], 0.8, rho=0.0, clock=rt.clock)
        assert r["updated"] is False, "rho=0 still updated"
        v2, _ = selfstate.get_value(s, "A", "order")
        assert abs(v2 - before) < 1e-12, f"value moved without evidence: {v2}"
        # feedback equal to current value produces zero delta
        r2 = selfstate.record_cluster(s, "A", "order", [3], before, clock=rt.clock)
        assert abs(r2["post"] - before) < 1e-12, "self-consistent feedback moved the value"
        return f"rho=0 and feedback=v both leave {before:.4f}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- interests
def interests_advance_on_contact() -> str:
    d, rt = fresh(fixture=False)
    try:
        states = []
        for _ in range(5):
            r = selfstate.touch_interest(rt.store, "book_x", rt.clock)
            states.append(r["state"])
        assert states == ["noticed", "candidate", "trial", "maintained", "maintained"], states
        return " -> ".join(states)
    finally:
        teardown(d)


# ---------------------------------------------------------------- affect
def affect_decays_by_elapsed_time() -> str:
    d, rt = fresh(fixture=False)
    try:
        s = rt.store
        eid = s.append("observation", "world", "simulator_observation",
                       {"object": "x", "action": "read", "text": "stub"},
                       episode="test")
        s.conn.execute("INSERT INTO world_actions(object_id,action,outcome,event_id,at)"
                       " VALUES('plant_mint','water',?,?,?)",
                       (json.dumps({"feedback": {"curiosity": 0.8, "care": 0.8}}),
                        eid, rt.clock.now()))
        a1 = selfstate.compute_affect(s, rt.clock)
        before = a1["valence"]
        assert before > 0.5, before
        rt.clock.skew += 3600 * 3          # three real hours later
        a2 = selfstate.compute_affect(s, rt.clock)
        assert abs(a2["valence"]) < abs(before), "valence did not decay with elapsed time"
        assert abs(a2["valence"] - before * 0.125) < 0.02, (a2["valence"], before)
        return f"valence {before:+.3f} -> {a2['valence']:+.3f} after 3h"
    finally:
        teardown(d)


def affect_without_evidence_is_neutral() -> str:
    d, rt = fresh(fixture=False)
    try:
        a = selfstate.compute_affect(rt.store, rt.clock)
        assert a["valence"] == 0.0, a
        assert a["basis"].find("outcomes_sampled") >= 0
        return "no samples -> valence 0, basis recorded"
    finally:
        teardown(d)


# ---------------------------------------------------------------- will
def will_follows_policy() -> str:
    d, rt = fresh(fixture=True)
    try:
        priv = will.decide(rt.store, rt.clock, request="读我的日记", target="private/x",
                           cost_units=1)
        assert priv["verdict"] == "decline", priv
        rt.store.conn.execute("UPDATE budget SET limit_u=0, used_u=0, reserved_u=0")
        poor = will.decide(rt.store, rt.clock, request="做一个大项目", target="notes/a.md",
                           cost_units=5)
        assert poor["verdict"] == "negotiate", poor
        rt.store.conn.execute("UPDATE budget SET limit_u=200")
        ok = will.decide(rt.store, rt.clock, request="整理一份清单", target="notes/a.md",
                         cost_units=2)
        assert ok["verdict"] == "accept", ok
        n = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM decisions WHERE context_json LIKE '%\"kind\":\"will\"%'"
        ).fetchone()["c"]
        assert n == 3, f"will decisions not recorded: {n}"
        return "decline(private) / negotiate(budget) / accept, all recorded"
    finally:
        teardown(d)


# ---------------------------------------------------------------- privacy
def private_never_leaks() -> str:
    d, rt = fresh(fixture=True)
    try:
        secret = "这是只应该留在私人空间的句子"
        rt.say(f"日记 {secret}")
        rows = [r["payload"] for r in rt.store.conn.execute("SELECT payload FROM events")]
        assert not any(secret in p for p in rows), "private text entered the event log"
        out = rt.say("私人")
        assert secret not in out, "listing printed private content"
        from karen.cli import main as cli_main
        exp = os.path.join(d, "export.json")
        cli_main(["export", "--state", d, "--out", exp])
        blob = open(exp, encoding="utf-8").read()
        assert secret not in blob, "export contained private content"
        return "absent from events, listing and export"
    finally:
        teardown(d)


# ---------------------------------------------------------------- delegation
def delegation_rejects_fake_success() -> str:
    d, rt = fresh(fixture=True)
    try:
        ok = rt.life.delegate("notes/ok.md", "# 摘要\n真实的摘要内容。\n", mode="ok")
        assert "通过验收" in ok, ok
        fake = rt.life.delegate("notes/fake.md", "# 摘要\n另一段摘要。\n", mode="no_artifact")
        assert "未通过验收" in fake, fake
        rows = {r["name"]: r for r in rt.life.store.conn.execute("SELECT * FROM capabilities")}
        assert rows["summarizer"]["ok"] >= 1 and rows["summarizer"]["fail"] >= 1, rows["summarizer"]
        return "ok accepted, no_artifact rejected, profile updated"
    finally:
        teardown(d)


def delegation_rejects_wrong_digest() -> str:
    d, rt = fresh(fixture=True)
    try:
        msg = rt.life.delegate("notes/w.md", "# 摘要\n内容与报告不符。\n", mode="wrong_digest")
        assert "未通过验收" in msg, msg
        assert "digest_mismatch" in msg, msg
        return "digest mismatch rejected"
    finally:
        teardown(d)


# ---------------------------------------------------------------- jobs
def jobs_lease_and_idle() -> str:
    d, rt = fresh(fixture=False)
    try:
        s, c = rt.store, rt.clock
        jid = autonomy.enqueue(s, "wake", c.now() - 1)
        first = autonomy.claim(s, c, "worker-a")
        second = autonomy.claim(s, c, "worker-b")
        assert first and first["id"] == jid, first
        assert second is None, "the same job was claimed twice"
        # expired lease goes back to pending, not to 'done'
        s.conn.execute("UPDATE jobs SET lease_until=? WHERE id=?", (c.now() - 5, jid))
        recovered = autonomy.recover(s, c)
        assert recovered == [jid], recovered
        row = s.conn.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()
        assert row["status"] == "pending", row["status"]
        return "single claim, expired lease requeued"
    finally:
        teardown(d)


def idle_tick_is_silent() -> str:
    d, rt = fresh(fixture=False)
    try:
        before = rt.store.conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
        for _ in range(5):
            r = autonomy.tick(rt.store, rt.clock, "w", {})
            assert r["ran"] is False, r
        after = rt.store.conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
        assert after == before, f"idle ticks wrote {after - before} events"
        return "5 idle ticks, 0 events"
    finally:
        teardown(d)


# ---------------------------------------------------------------- world
def world_actions_change_state() -> str:
    d, rt = fresh(fixture=True)
    try:
        w = rt.life.world
        before = w.get("plant_mint")["state"]["moisture"]
        r = w.act("plant_mint", "water")
        after = w.get("plant_mint")["state"]["moisture"]
        assert after == before + 1, (before, after)
        assert r["feedback"]["care"] > 0
        # acted twice in a row: the second watering is reported as too much
        r2 = w.act("plant_mint", "water")
        assert r2["feedback"]["care"] < 0, r2["feedback"]
        return f"moisture {before}->{after}, over-watering penalised"
    finally:
        teardown(d)


def interest_forms_from_actions() -> str:
    """Six autonomous steps must produce a non-zero evaluation and a trial or
    maintained interest, from zero initial history."""
    d, rt = fresh(fixture=False)
    try:
        for _ in range(6):
            rt.life.step()
        vals = selfstate.all_values(rt.store)
        assert vals, "no evaluation was formed"
        top = max((max(v.values()), k) for k, v in vals.items())
        assert top[0] > 0.05, f"evaluation stayed near zero: {vals}"
        ints = selfstate.interests(rt.store)
        assert ints and ints[0]["state"] in ("trial", "maintained"), ints
        return f"top {top[1]} v={top[0]:.3f}, interest {ints[0]['state']}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- migration
def migration_upgrades_and_refuses_future() -> str:
    d = tempfile.mkdtemp(prefix="karen-mig-")
    try:
        rt = Runtime(d, offline=True, fixture=False)
        rt.store.conn.execute("UPDATE meta SET value='2.0.0' WHERE key='schema_version'")
        rt.close()
        rt2 = Runtime(d, offline=True, fixture=False)
        v = rt2.store.conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()["value"]
        assert v == core.SCHEMA_VERSION, v
        rt2.store.conn.execute("UPDATE meta SET value='9.9.9' WHERE key='schema_version'")
        rt2.close()
        try:
            Runtime(d, offline=True, fixture=False)
            raise AssertionError("a newer database was opened by an older build")
        except core.InvalidSchema:
            pass
        return "2.0.0 upgraded in place; 9.9.9 refused"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def h1_evaluation_changes_choice() -> str:
    """Causal path for H: identical world, identical beliefs, only the object
    evaluation differs. The deterministic policy must pick a different object."""
    picks = {}
    for label, seed_v in (("no_history", None), ("with_history", 0.15)):
        d, rt = fresh(fixture=False)
        try:
            if seed_v is not None:
                rt.store.conn.execute(
                    "INSERT INTO evaluations(object_id,dim,value,uncertainty,version,updated_at)"
                    " VALUES('book_letters','curiosity',?,0.2,1,?)",
                    (seed_v, rt.clock.now()))
            cands = rt.life.candidates()
            picks[label] = cands[0]["object"]
            picks[label + "_score"] = cands[0]["total"]
        finally:
            teardown(d)
    assert picks["no_history"] == "book_field", picks
    assert picks["with_history"] == "book_letters", picks
    return (f"同分时默认 {picks['no_history']}；"
            f"只把 v(book_letters) 设为 0.15 后选 {picks['with_history']}"
            f"（{picks['no_history_score']:.4f} vs {picks['with_history_score']:.4f}）")


def main() -> int:
    check("L1", "V1 演算复现", v1_worked_example)
    check("L2", "撤回后按有效来源重算", v1_retraction_recomputes)
    check("L3", "无自反馈、无证据不更新", v1_no_self_feedback)
    check("L4", "兴趣状态机", interests_advance_on_contact)
    check("L5", "情绪按真实时间衰减", affect_decays_by_elapsed_time)
    check("L6", "无证据时中性", affect_without_evidence_is_neutral)
    check("L7", "意愿：拒绝/协商/接受", will_follows_policy)
    check("L8", "私人内容不外泄", private_never_leaks)
    check("L9", "派单验收拒绝假成功", delegation_rejects_fake_success)
    check("L10", "派单验收拒绝摘要不符", delegation_rejects_wrong_digest)
    check("L11", "任务租约与恢复", jobs_lease_and_idle)
    check("L12", "空闲零事件", idle_tick_is_silent)
    check("L13", "世界动作改变状态", world_actions_change_state)
    check("L14", "经历形成评价与兴趣", interest_forms_from_actions)
    check("L15", "迁移升级与拒绝未来版本", migration_upgrades_and_refuses_future)
    check("H1", "评价改变选择（因果通路）", h1_evaluation_changes_choice)

    npass = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{npass}/{len(RESULTS)} passed")
    with open(os.path.join(HERE, "life_results.json"), "w") as f:
        json.dump([{"id": i, "ok": ok, "detail": d} for i, ok, d in RESULTS], f,
                  ensure_ascii=False, indent=1)
    return 0 if npass == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
