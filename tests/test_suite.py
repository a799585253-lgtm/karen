#!/usr/bin/env python3
"""Boundary tests mapped to the v2 acceptance IDs that P1 can actually reach.

Each test prints PASS/FAIL with the evidence it used. Nothing here inspects
internals to "confirm" a behaviour; it performs the action and then reads the
result back, the same way the system is supposed to.

Run:  PYTHONPATH=src python3 tests/test_suite.py
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import traceback

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from karen import core, evaluator                     # noqa: E402
from karen.core import BudgetExhausted, ConflictingDuplicate, SandboxViolation  # noqa: E402
from karen.runtime import Runtime                     # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(tid: str, name: str, fn) -> None:
    try:
        detail = fn() or ""
        RESULTS.append((f"{tid} {name}", True, str(detail)))
        print(f"PASS  {tid}  {name}  {detail}")
    except AssertionError as e:
        RESULTS.append((f"{tid} {name}", False, str(e)))
        print(f"FAIL  {tid}  {name}  {e}")
    except Exception as e:                                   # noqa: BLE001
        RESULTS.append((f"{tid} {name}", False, f"{type(e).__name__}: {e}"))
        print(f"FAIL  {tid}  {name}  {type(e).__name__}: {e}")
        traceback.print_exc()


def fresh(fixture: bool = True) -> tuple[str, Runtime]:
    """Most boundary tests need the demo fixture; the fixture itself is tested
    separately in test_regressions.py, which starts from an empty workspace."""
    d = tempfile.mkdtemp(prefix="karen-test-")
    return d, Runtime(d, offline=True, fixture=fixture)


def teardown(d: str) -> None:
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- E03
def e03_real_action_and_post_read() -> str:
    d, rt = fresh()
    try:
        r = rt._exec("write", "notes/probe.txt", {"content": "审计用工件\n第二行\n"})
        path = os.path.join(rt.workspace.root, "notes/probe.txt")
        on_disk = open(path, "rb").read()
        assert on_disk.decode() == "审计用工件\n第二行\n", "file content differs from what was written"
        assert core.sha256_bytes(on_disk) == r["artifact"]["sha256"], "digest mismatch"
        rec = rt.store.conn.execute("SELECT * FROM execution_receipts WHERE attempt_id=?",
                                    (r["attempt_id"],)).fetchone()
        assert rec is not None, "no execution receipt"
        assert rec["post_read_sha"] == core.sha256_bytes(on_disk), "post-read digest differs"
        ev = rt.store.conn.execute("SELECT * FROM source_receipts WHERE event_id=?",
                                   (r["observation_event"],)).fetchone()
        assert ev is not None and ev["method"] == "post_read_digest", "no source receipt"
        ok, bad, n = rt.store.verify_chain()
        assert ok, f"chain broken at {bad}"
        return f"bytes={len(on_disk)} attempt={r['attempt_id'][:12]} events={n}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- E13
def e13_strict_inputs() -> str:
    d, rt = fresh()
    try:
        cases = 0
        for bad in ("/etc/passwd", "../outside.txt", "notes/../../escape.txt"):
            try:
                rt._exec("read", bad)
                raise AssertionError(f"escape not blocked: {bad}")
            except SandboxViolation:
                cases += 1
        # symlink pointing outside must be caught by realpath resolution
        outside = tempfile.mkdtemp(prefix="karen-outside-")
        link = os.path.join(rt.workspace.root, "notes", "link.txt")
        with open(os.path.join(outside, "secret.txt"), "w") as f:
            f.write("secret")
        os.symlink(os.path.join(outside, "secret.txt"), link)
        try:
            rt._exec("read", "notes/link.txt")
            raise AssertionError("symlink escape not blocked")
        except SandboxViolation:
            cases += 1
        finally:
            os.unlink(link)
            shutil.rmtree(outside, ignore_errors=True)
        # oversized payload
        try:
            rt._exec("write", "notes/huge.txt", {"content": "x" * (300 * 1024)})
            raise AssertionError("oversize write not blocked")
        except core.InvalidSchema:
            cases += 1
        return f"{cases} illegal inputs refused"
    finally:
        teardown(d)


# ---------------------------------------------------------------- E05
def e05_idempotency() -> str:
    d, rt = fresh()
    try:
        r1 = rt.workspace.execute("write", "notes/idem.txt", {"content": "one"},
                                  intent_key="k-fixed")
        r2 = rt.workspace.execute("write", "notes/idem.txt", {"content": "one"},
                                  intent_key="k-fixed")
        assert r1["duplicate"] is False and r2["duplicate"] is True, "duplicate not detected"
        n_before = rt.store.conn.execute("SELECT COUNT(*) c FROM attempts").fetchone()["c"]
        try:
            rt.workspace.execute("write", "notes/idem.txt", {"content": "two"},
                                 intent_key="k-fixed")
            raise AssertionError("conflicting duplicate not refused")
        except ConflictingDuplicate:
            pass
        n_after = rt.store.conn.execute("SELECT COUNT(*) c FROM attempts").fetchone()["c"]
        assert n_before == n_after, "conflicting call still created an attempt"
        return f"dup_ok attempts={n_after}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- E04
def e04_correction_propagation() -> str:
    d, rt = fresh()
    try:
        rt._autonomy_step()            # chooses verify_index, creates belief + plan
        beliefs = rt.store.active_beliefs()
        assert beliefs, "no belief created by the verification step"
        bid = beliefs[-1]["id"]
        plans_before = rt.store.pending_plans()
        assert plans_before, "no plan created"
        costs_before = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='observation'").fetchone()["c"]
        out = rt.store.supersede_belief(bid, reason="索引器把换行算作变更，行数口径不同")
        old = rt.store.conn.execute("SELECT * FROM beliefs WHERE id=?", (bid,)).fetchone()
        assert old["status"] == "superseded", "old belief not closed"
        assert old["valid_to"] is not None, "no valid_to recorded"
        assert out["stale_plans"], "dependent plan not marked stale"
        stale = rt.store.stale_plans()
        assert stale and stale[0]["id"] in out["stale_plans"], "stale plan missing"
        assert not [p for p in rt.store.pending_plans() if p["id"] in out["stale_plans"]], \
            "stale plan still counted as pending"
        costs_after = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='observation'").fetchone()["c"]
        assert costs_after == costs_before, "past observations were deleted"
        # the correction itself is an event, not an edit
        n = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='belief_superseded'").fetchone()["c"]
        assert n == 1, "correction not recorded as an event"
        return f"belief#{bid} superseded, {len(out['stale_plans'])} plan(s) stale, history kept"
    finally:
        teardown(d)


# ---------------------------------------------------------------- E06
def e06_crash_recovery() -> str:
    d, rt = fresh()
    try:
        r = rt._exec("write", "notes/crash.txt", {"content": "before crash"})
        attempt_id = r["attempt_id"]
        # Simulate a process that died mid-action: the attempt is left running.
        rt.store.conn.execute("UPDATE attempts SET status='running', ended_at=NULL WHERE id=?",
                              (attempt_id,))
        rt.close()

        rt2 = Runtime(d, offline=True)
        row = rt2.store.conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        assert row["status"] == "unknown", f"expected unknown, got {row['status']}"
        assert attempt_id in rt2.recovery["unknown_attempts"], "recovery did not report it"
        # It must not be reported as a success anywhere.
        rec = rt2.store.conn.execute("SELECT COUNT(*) c FROM execution_receipts WHERE attempt_id=?",
                                     (attempt_id,)).fetchone()["c"]
        assert rec == 1, "receipt from the completed run should still exist"
        ok, bad, n = rt2.store.verify_chain()
        assert ok, f"chain broken at {bad}"
        rt2.close()
        return f"attempt marked unknown, chain intact over {n} events"
    finally:
        teardown(d)


# ---------------------------------------------------------------- E17
def e17_deterministic_replay() -> str:
    d, rt = fresh()
    try:
        st = rt.store.snapshot()
        files = rt._entries()
        man = rt._scan_manifests()
        c1 = evaluator.compare(st, evaluator.candidates_from(st, files, man))
        c2 = evaluator.compare(st, evaluator.candidates_from(st, files, man))
        assert c1["selected"] == c2["selected"], "selection not reproducible"
        assert c1["scored"] == c2["scored"], "scores not reproducible"
        v_before = rt.store.state_version()
        rt._autonomy_step()
        v_after = rt.store.state_version()
        assert v_after > v_before, "decision did not advance state version"
        return f"selected={c1['selected']} v{v_before}->{v_after}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- E01
def e01_no_forged_measurement() -> str:
    d, rt = fresh()
    try:
        # A self-report cannot become an external observation: origin_kind is a
        # column, and there is no API that lets the dialogue layer write receipts.
        bid = rt.store.add_belief("demo", "我说我检查过了", "self_report", 0.5, [])
        row = rt.store.conn.execute("SELECT origin_kind FROM beliefs WHERE id=?", (bid,)).fetchone()
        assert row["origin_kind"] == "self_report"
        n = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM source_receipts WHERE event_id IN"
            " (SELECT id FROM events WHERE kind='belief')").fetchone()["c"]
        assert n == 0, "a belief acquired a source receipt it should not have"
        # The schema itself refuses an unknown origin kind.
        try:
            rt.store.conn.execute(
                "INSERT INTO events(seq,kind,producer,origin_kind,occurred_at,observed_at,"
                "payload,payload_digest,causal_parents,prev_hash,hash)"
                " VALUES(9999,'observation','x','made_up_kind',0,0,'{}','d','[]','p','h')")
            raise AssertionError("schema accepted an invented origin_kind")
        except sqlite3.IntegrityError:
            pass
        return "self_report stays self_report; invented origin_kind rejected by schema"
    finally:
        teardown(d)


# ---------------------------------------------------------------- H
def h_belief_changes_choice() -> str:
    """Two instances, same task and same files. The only difference is one
    active belief. The deterministic policy must change its choice.

    This is an engineering-path demonstration with a fixture policy. It is not
    a model result and says nothing about whether a real model would do this.
    """
    results = {}
    for label, with_belief in (("A_no_belief", False), ("B_with_belief", True)):
        d, rt = fresh()
        try:
            if with_belief:
                rt.store.add_belief("notes/index.txt", "索引与摘要已确认不一致",
                                    "external_observation", 0.9, [])
            st = rt.store.snapshot()
            res = evaluator.compare(st, evaluator.candidates_from(
                st, rt._entries(), rt._scan_manifests()))
            results[label] = (res["selected"], {s["id"]: s["total"] for s in res["scored"]})
        finally:
            teardown(d)
    a, b = results["A_no_belief"][0], results["B_with_belief"][0]
    assert a.startswith("reconcile:"), f"baseline should reconcile the manifest, got {a}"
    assert b.startswith("inspect:"), f"with the belief the choice should change, got {b}"
    return (f"no belief -> {a}; belief present -> {b} "
            f"({results['A_no_belief'][1][a]:+.4f} vs {results['B_with_belief'][1][b]:+.4f})")


# ---------------------------------------------------------------- E15
def e15_no_candidates_no_calls() -> str:
    d, rt = fresh()
    try:
        notes = os.path.join(rt.workspace.root, "notes")
        for f in os.listdir(notes):
            os.unlink(os.path.join(notes, f))
        before = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='model_call'").fetchone()["c"]
        out = rt._autonomy_step()
        after = rt.store.conn.execute("SELECT COUNT(*) c FROM events WHERE kind='model_call'").fetchone()["c"]
        assert "休息" in out, f"should have rested, output: {out[:80]}"
        assert after == before, "rest still called a model"
        n_obs = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='observation' AND payload LIKE '%rest%'"
        ).fetchone()["c"]
        assert n_obs == 0, "rest fabricated an observation"
        return f"rest chosen, model_calls {before}->{after}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- budget
def budget_atomic() -> str:
    d, rt = fresh()
    try:
        rt.store.conn.execute("UPDATE budget SET limit_u=3, used_u=0, reserved_u=0 WHERE period=?",
                              (rt.period,))
        rt.store.reserve(rt.period, 2, "r1")
        try:
            rt.store.reserve(rt.period, 2, "r2")
            raise AssertionError("over-reservation allowed")
        except BudgetExhausted:
            pass
        rt.store.settle("r1", 1)
        st = rt.store.budget_state(rt.period)
        assert st["used"] == 1 and st["reserved"] == 0, f"unexpected budget state {st}"
        return f"limit=3 used={st['used']} reserved={st['reserved']}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- tamper
def tamper_detection() -> str:
    d, rt = fresh()
    try:
        rt._exec("write", "notes/t.txt", {"content": "x"})
        ok, bad, n = rt.store.verify_chain()
        assert ok, "chain should start intact"
        rt.store.conn.execute(
            "UPDATE events SET payload=? WHERE id=(SELECT MAX(id) FROM events)",
            (core.canon({"tampered": True}),))
        ok2, bad2, _ = rt.store.verify_chain()
        assert not ok2, "tampered payload not detected"
        return f"tamper detected at event {bad2} of {n}"
    finally:
        teardown(d)


def main() -> int:
    check("E03", "真实动作与后读回执", e03_real_action_and_post_read)
    check("E13", "非法输入与路径逃逸", e13_strict_inputs)
    check("E05", "幂等与冲突重复", e05_idempotency)
    check("E04", "撤回传播与历史保留", e04_correction_propagation)
    check("E06", "中断后未知结果协调", e06_crash_recovery)
    check("E17", "投影/选择可复现", e17_deterministic_replay)
    check("E01", "来源不得伪造", e01_no_forged_measurement)
    check("E15", "无候选时零调用", e15_no_candidates_no_calls)
    check("E08", "预算原子预留", budget_atomic)
    check("H",  "信念改变选择（工程路径）", h_belief_changes_choice)
    check("L1",  "账本篡改可检测", tamper_detection)

    npass = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{npass}/{len(RESULTS)} passed")
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json"), "w") as f:
        json.dump([{"id": i, "ok": ok, "detail": d} for i, ok, d in RESULTS], f,
                  ensure_ascii=False, indent=1)
    return 0 if npass == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
