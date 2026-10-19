#!/usr/bin/env python3
"""Regressions for the P1 review findings.

Every test here corresponds to a defect that was reproduced against the first
cut. They are written to fail on that version: R1 fails because the old
executor replayed a stale receipt, R7 fails because it retried unknown work, R9
fails because success was marked before the receipt existed.

Run:  PYTHONPATH=src python3 tests/test_regressions.py
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import core, evaluator                        # noqa: E402
from karen.core import ConflictingDuplicate, OutcomeUnknown   # noqa: E402
from karen.runtime import Runtime                        # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SRC = os.path.join(HERE, "..", "src")


def check(rid: str, name: str, fn) -> None:
    try:
        detail = fn() or ""
        RESULTS.append((f"{rid} {name}", True, str(detail)))
        print(f"PASS  {rid}  {name}  {detail}")
    except AssertionError as e:
        RESULTS.append((f"{rid} {name}", False, str(e)))
        print(f"FAIL  {rid}  {name}  {e}")
    except Exception as e:                                    # noqa: BLE001
        RESULTS.append((f"{rid} {name}", False, f"{type(e).__name__}: {e}"))
        print(f"FAIL  {rid}  {name}  {type(e).__name__}: {e}")
        traceback.print_exc()


def fresh(fixture: bool = True) -> tuple[str, Runtime]:
    d = tempfile.mkdtemp(prefix="karen-reg-")
    return d, Runtime(d, offline=True, fixture=fixture)


def teardown(d: str) -> None:
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- R1
def r1_observation_is_fresh() -> str:
    """Read, modify the file behind the executor's back, read again. The second
    reading must describe the current bytes, not replay the first."""
    d, rt = fresh()
    try:
        first = rt._exec("read", "notes/beta.md")
        p = os.path.join(rt.workspace.root, "notes/beta.md")
        with open(p, "w", encoding="utf-8") as f:
            f.write("完全不同的内容\n第二行\n第三行\n")
        second = rt._exec("read", "notes/beta.md")
        assert second["duplicate"] is False, "second read was replayed as a duplicate"
        assert second["observation_event"] != first["observation_event"], \
            "second read reused the first observation event"
        on_disk = open(p, "rb").read()
        assert second["artifact"]["sha256"] == core.sha256_bytes(on_disk), \
            "second observation digest does not match the file on disk"
        assert second["artifact"]["bytes"] == len(on_disk), "byte count is stale"
        assert second["line_count"] == 3, f"line count {second['line_count']} != 3"
        return (f"two observations #{first['observation_event']},"
                f"#{second['observation_event']}, second matches current bytes")
    finally:
        teardown(d)


# ---------------------------------------------------------------- R2
def r2_effect_retry_replays() -> str:
    d, rt = fresh()
    try:
        a = rt.workspace.execute("write", "notes/x.txt", {"content": "same"}, intent_key="k1")
        b = rt.workspace.execute("write", "notes/x.txt", {"content": "same"}, intent_key="k1")
        assert b["duplicate"] is True and b["attempt_id"] == a["attempt_id"], \
            "same intent was not replayed"
        assert b["observed_at"] == a["observed_at"], "replay lost the original timestamp"
        return f"replay keeps attempt {a['attempt_id'][:12]} and its time"
    finally:
        teardown(d)


# ---------------------------------------------------------------- R3
def r3_new_intent_is_not_deduped() -> str:
    """A deliberate second write of the same bytes must happen, not be swallowed
    by the idempotency key of the first."""
    d, rt = fresh()
    try:
        a = rt.workspace.execute("write", "notes/x.txt", {"content": "same"},
                                 intent_key="deliberate-1")
        b = rt.workspace.execute("write", "notes/x.txt", {"content": "same"},
                                 intent_key="deliberate-2")
        assert b["duplicate"] is False, "a new intent was treated as a replay"
        assert b["attempt_id"] != a["attempt_id"], "new intent reused the old attempt"
        return "two distinct intents produced two attempts"
    finally:
        teardown(d)


# ---------------------------------------------------------------- R4
def r4_plan_executes_and_completes() -> str:
    d, rt = fresh()
    try:
        v = rt._reconcile_manifest(rt._scan_manifests()[0])
        assert v["ok"], f"reconcile failed: {v}"
        plan = rt.store.conn.execute("SELECT * FROM plans WHERE id=?",
                                     (v["plan_id"],)).fetchone()
        before = open(os.path.join(rt.workspace.root, "notes/index.txt"),
                      encoding="utf-8").read()
        r = rt._run_plan(dict(plan))
        after = open(os.path.join(rt.workspace.root, "notes/index.txt"),
                     encoding="utf-8").read()
        assert r["status"] == "done", f"plan did not complete: {r}"
        assert before != after, "plan reported done but the file did not change"
        hit = evaluator.find_manifest(after)
        assert hit and hit[1] == v["actual"], f"manifest still wrong: {hit}"
        row = rt.store.conn.execute("SELECT status FROM plans WHERE id=?",
                                    (v["plan_id"],)).fetchone()
        assert row["status"] == "done", f"plan status is {row['status']}"
        return f"index rewritten to {hit[1]} lines, plan done, event #{r['event']}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- R5
def r5_plan_failure_is_recorded() -> str:
    d, rt = fresh()
    try:
        rt.store.add_plan("plan:bad", "改写一个不存在的条目", depends_on=[],
                          action="rewrite_manifest_entry", target="notes/index.txt",
                          params={"ref": "nosuch.md", "lines": 3},
                          completion_test="不存在的条目被写入")
        plan = rt.store.conn.execute("SELECT * FROM plans WHERE id='plan:bad'").fetchone()
        r = rt._run_plan(dict(plan))
        assert r["status"] in ("failed", "abandoned"), f"expected failure, got {r}"
        row = rt.store.conn.execute("SELECT status FROM plans WHERE id='plan:bad'").fetchone()
        assert row["status"] in ("failed", "abandoned"), f"status is {row['status']}"
        return f"plan ended as {row['status']}: {r['detail'][:60]}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- R6
def r6_stale_review_concludes() -> str:
    d, rt = fresh()
    try:
        v = rt._reconcile_manifest(rt._scan_manifests()[0])
        rt.store.supersede_belief(v["belief_id"], reason="索引器把换行算作变更",
                                  new_claim="更正：索引器把换行算作变更")
        stale = rt.store.stale_plans()
        assert stale, "plan was not marked stale"
        r = rt._replan(dict(stale[0]))
        row = rt.store.conn.execute("SELECT status FROM plans WHERE id=?",
                                    (stale[0]["id"],)).fetchone()
        assert r["status"] in ("abandoned", "pending"), f"no conclusion: {r}"
        assert row["status"] != "stale", "plan is still stale after review"
        return f"plan left stale as {row['status']}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- R7
def r7_unknown_blocks_retry() -> str:
    d, rt = fresh()
    try:
        a = rt.workspace.execute("write", "notes/u.txt", {"content": "v1"}, intent_key="kk")
        rt.store.conn.execute("UPDATE attempts SET status='unknown' WHERE id=?",
                              (a["attempt_id"],))
        try:
            rt.workspace.execute("write", "notes/u.txt", {"content": "v1"}, intent_key="kk")
            raise AssertionError("unknown outcome was retried without reconciling")
        except OutcomeUnknown:
            pass
        return "retry refused until reconcile"
    finally:
        teardown(d)


# ---------------------------------------------------------------- R8
def r8_reconcile_detects_conflict() -> str:
    d, rt = fresh()
    try:
        a = rt.workspace.execute("write", "notes/c.txt", {"content": "wanted"},
                                 intent_key="kc")
        rt.store.conn.execute("UPDATE attempts SET status='unknown' WHERE id=?",
                              (a["attempt_id"],))
        # Someone else changed the file after the interrupted attempt.
        with open(os.path.join(rt.workspace.root, "notes/c.txt"), "w",
                  encoding="utf-8") as f:
            f.write("edited by someone else")
        r = rt.workspace.reconcile(a["attempt_id"])
        assert r["verdict"] == "conflict", f"expected conflict, got {r}"
        body = open(os.path.join(rt.workspace.root, "notes/c.txt"),
                    encoding="utf-8").read()
        assert body == "edited by someone else", "reconcile overwrote the external edit"
        return "conflict detected, external edit preserved"
    finally:
        teardown(d)


# ---------------------------------------------------------------- R9
KILL_CHILD = """
import sys
sys.path.insert(0, sys.argv[2])
from karen.runtime import Runtime
rt = Runtime(sys.argv[1], offline=True)
rt.workspace.execute("write", "notes/killed.txt", {"content": "half-done"})
print("SHOULD NOT REACH HERE")
"""


def r9_sigkill_mid_commit() -> str:
    """Kill the process between the filesystem write and the database commit.

    The attempt must come back as unknown with no receipt; it must never appear
    as succeeded without evidence.
    """
    d, rt = fresh()
    marker = os.path.join(d, "fault.marker")
    rt.close()
    env = dict(os.environ, PYTHONPATH=os.path.abspath(SRC),
               KAREN_FAULT="after_io", KAREN_FAULT_MARKER=marker,
               KAREN_FAULT_SLEEP="30")
    child = subprocess.Popen([sys.executable, "-c", KILL_CHILD, d, os.path.abspath(SRC)],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.time() + 10
    while time.time() < deadline and not os.path.exists(marker):
        time.sleep(0.05)
    assert os.path.exists(marker), "child never reached the fault point"
    os.kill(child.pid, signal.SIGKILL)
    child.wait(timeout=10)

    rt2 = Runtime(d, offline=True)
    try:
        rows = rt2.store.conn.execute(
            "SELECT * FROM attempts WHERE status='unknown'").fetchall()
        assert len(rows) == 1, f"expected one unknown attempt, got {len(rows)}"
        aid = rows[0]["id"]
        rec = rt2.store.conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE attempt_id=?", (aid,)).fetchone()["c"]
        assert rec == 0, "an interrupted attempt has a receipt"
        ok, bad, n = rt2.store.verify_chain()
        assert ok, f"chain broken at {bad}"
        # The file did reach disk; reconcile must say so rather than guess.
        verdict = rt2.workspace.reconcile(aid)
        assert verdict["verdict"] == "completed", f"reconcile said {verdict['verdict']}"
        after = rt2.store.conn.execute("SELECT status FROM attempts WHERE id=?",
                                       (aid,)).fetchone()["status"]
        assert after == "succeeded", f"reconciled status is {after}"
        return f"unknown -> reconcile completed; {n} events, chain intact"
    finally:
        rt2.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- R10
def r10_fixture_is_opt_in() -> str:
    d, rt = fresh(fixture=False)
    try:
        notes = os.path.join(rt.workspace.root, "notes")
        files = os.listdir(notes) if os.path.isdir(notes) else []
        assert files == [], f"a normal instance was seeded with {files}"
        out = rt._autonomy_step()
        assert "休息" in out, f"empty workspace should rest, got: {out[:120]}"
        return "empty start, first step rests"
    finally:
        teardown(d)


# ---------------------------------------------------------------- R11
def r11_renamed_files_still_work() -> str:
    """The candidates must come from content, not from the fixture's names."""
    d, rt = fresh()
    try:
        notes = os.path.join(rt.workspace.root, "notes")
        os.rename(os.path.join(notes, "alpha.md"), os.path.join(notes, "gamma.md"))
        os.rename(os.path.join(notes, "index.txt"), os.path.join(notes, "manifest.txt"))
        with open(os.path.join(notes, "manifest.txt"), "w", encoding="utf-8") as f:
            f.write("gamma.md 3 行 摘要 5f2c\n")
        man = rt._scan_manifests()
        assert man and man[0]["ref"] == "gamma.md", f"manifest not found: {man}"
        cands = evaluator.candidates_from(rt.store.snapshot(), rt._entries(), man)
        kinds = {c["kind"] for c in cands}
        assert "reconcile_manifest" in kinds, f"no manifest candidate after rename: {kinds}"
        assert not any("alpha" in c["id"] for c in cands), "still keyed to the old name"
        return f"found {man[0]['path']} -> {man[0]['ref']}"
    finally:
        teardown(d)


# ---------------------------------------------------------------- F1
def f1_new_command_is_a_new_intent() -> str:
    """A→B→A through the public entry point. The third command is a new request,
    not a retry of the first, so the disk must end up holding A."""
    d, rt = fresh()
    try:
        rt.say("写 memo.txt :: A")
        rt.say("写 memo.txt :: B")
        rt.say("写 memo.txt :: A")
        p = os.path.join(rt.workspace.root, "notes/memo.txt")
        body = open(p, encoding="utf-8").read()
        assert body == "A", f"disk holds {body!r}, expected 'A'"
        n_intents = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM intents WHERE action='write'").fetchone()["c"]
        n_attempts = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM attempts a JOIN intents i ON i.id=a.intent_id"
            " WHERE i.action='write'").fetchone()["c"]
        assert n_intents == 3, f"expected 3 write intents, got {n_intents}"
        assert n_attempts == 3, f"expected 3 write attempts, got {n_attempts}"
        return "disk=A, 3 intents, 3 attempts"
    finally:
        teardown(d)


# ---------------------------------------------------------------- F2
def f2_reconcile_leaves_complete_evidence() -> str:
    """After a real SIGKILL and a reconcile, replaying the same intent must return
    an observation, a receipt and an artifact -- not a success with null fields."""
    d, rt = fresh()
    marker = os.path.join(d, "fault.marker")
    rt.close()
    env = dict(os.environ, PYTHONPATH=os.path.abspath(SRC),
               KAREN_FAULT="after_io", KAREN_FAULT_MARKER=marker,
               KAREN_FAULT_SLEEP="30")
    child = subprocess.Popen([sys.executable, "-c", KILL_CHILD, d, os.path.abspath(SRC)],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.time() + 10
    while time.time() < deadline and not os.path.exists(marker):
        time.sleep(0.05)
    assert os.path.exists(marker), "child never reached the fault point"
    os.kill(child.pid, signal.SIGKILL)
    child.wait(timeout=10)

    rt2 = Runtime(d, offline=True)
    try:
        aid = rt2.store.conn.execute(
            "SELECT id FROM attempts WHERE status='unknown'").fetchone()["id"]
        intent = rt2.store.conn.execute(
            "SELECT i.* FROM intents i JOIN attempts a ON a.intent_id=i.id WHERE a.id=?",
            (aid,)).fetchone()
        verdict = rt2.workspace.reconcile(aid)
        assert verdict["verdict"] == "completed", f"reconcile said {verdict}"
        assert verdict["observation_event"], "reconcile created no observation"
        n_rec = rt2.store.conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE attempt_id=?", (aid,)).fetchone()["c"]
        assert n_rec == 1, f"expected 1 receipt after reconcile, got {n_rec}"

        replay = rt2.workspace.execute("write", "notes/killed.txt",
                                       {"content": "half-done"},
                                       intent_key=intent["intent_key"])
        assert replay["duplicate"] is True, "same intent was not replayed"
        assert replay["observation_event"], "replay returned no observation event"
        assert replay["artifact"]["sha256"], "replay returned no digest"
        assert replay["artifact"]["bytes"] == len("half-done"), \
            f"replay bytes {replay['artifact']['bytes']}"
        on_disk = open(os.path.join(rt2.workspace.root, "notes/killed.txt"), "rb").read()
        assert replay["artifact"]["sha256"] == core.sha256_bytes(on_disk), \
            "replay digest does not match the file"

        # The receipt must say it was recovered, not that it was the original run.
        rec = rt2.store.conn.execute(
            "SELECT * FROM execution_receipts WHERE attempt_id=?", (aid,)).fetchone()
        assert json.loads(rec["detail"]).get("recovered") is True, "receipt not marked recovered"
        assert json.loads(rec["detail"]).get("method") == "reconciliation"

        # Reconciling again must not create a second success or receipt.
        again = rt2.workspace.reconcile(aid)
        assert again["verdict"] == "already_succeeded", f"second reconcile: {again}"
        n_rec2 = rt2.store.conn.execute(
            "SELECT COUNT(*) c FROM execution_receipts WHERE attempt_id=?", (aid,)).fetchone()["c"]
        assert n_rec2 == 1, f"second reconcile created another receipt ({n_rec2})"
        return "reconcile->replay returns full evidence; second reconcile is a no-op"
    finally:
        rt2.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- F3
def f3_discovery_respects_sandbox() -> str:
    """A symlink in notes/ pointing outside must not feed the planner, even
    though scanning is 'only discovery'."""
    d, rt = fresh()
    outside = tempfile.mkdtemp(prefix="karen-outside-")
    try:
        secret = os.path.join(outside, "secret.txt")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("omega.md 99 行 摘要 dead\n")
        link = os.path.join(rt.workspace.root, "notes", "looks_innocent.txt")
        os.symlink(secret, link)

        before = rt.store.conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
        found = rt._scan_manifests()
        after = rt.store.conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
        assert after == before, "discovery created events"
        assert all(m["ref"] != "omega.md" for m in found), \
            f"outside content leaked into candidates: {found}"

        cands = evaluator.candidates_from(rt.store.snapshot(), rt._entries(), found)
        blob = json.dumps(cands, ensure_ascii=False)
        assert "omega" not in blob, "refused file's content reached the candidate list"

        # The same refusal must hold on the public path.
        out = rt.say("继续")
        assert "omega" not in out, f"refused content appeared in a reply: {out[:120]}"
        os.unlink(link)
        return "outside symlink ignored by scan and by 继续"
    finally:
        try:
            os.unlink(os.path.join(rt.workspace.root, "notes", "looks_innocent.txt"))
        except OSError:
            pass
        shutil.rmtree(outside, ignore_errors=True)
        teardown(d)


def main() -> int:
    check("R1", "观测新鲜度（不回放旧回执）", r1_observation_is_fresh)
    check("R2", "同意图重试保持原结果与时间", r2_effect_retry_replays)
    check("R3", "同参数新意图不被吞掉", r3_new_intent_is_not_deduped)
    check("R4", "计划执行→产物变化→完成", r4_plan_executes_and_completes)
    check("R5", "计划失败被记录而非假装", r5_plan_failure_is_recorded)
    check("R6", "陈旧计划重审有结论", r6_stale_review_concludes)
    check("R7", "未知结果不得直接重试", r7_unknown_blocks_retry)
    check("R8", "协调能识别外部冲突", r8_reconcile_detects_conflict)
    check("R9", "真实强杀边界（写盘后提交前）", r9_sigkill_mid_commit)
    check("R10", "夹具 opt-in，默认空史", r10_fixture_is_opt_in)
    check("R11", "改名后仍能发现清单", r11_renamed_files_still_work)
    check("F1", "新指令是新意图（公开入口 A→B→A）", f1_new_command_is_a_new_intent)
    check("F2", "恢复后证据完整且可回放", f2_reconcile_leaves_complete_evidence)
    check("F3", "候选发现遵守沙箱边界", f3_discovery_respects_sandbox)

    npass = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{npass}/{len(RESULTS)} passed")
    with open(os.path.join(HERE, "regression_results.json"), "w") as f:
        json.dump([{"id": i, "ok": ok, "detail": d} for i, ok, d in RESULTS], f,
                  ensure_ascii=False, indent=1)
    return 0 if npass == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
