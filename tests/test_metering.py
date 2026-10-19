#!/usr/bin/env python3
"""Metering tests. No network: the HTTP layer is replaced by a fake transport.

These are the checks that must pass before any paid call is allowed: a price is
required, the cap holds, an unknown cost is not free, and no prompt text reaches
the log.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import traceback
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import core, metering, spend as ledger       # noqa: E402
from karen.runtime import Runtime                       # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(tid, name, fn):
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


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None


class Transport:
    """Programmable stand-in for urlopen."""

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = 0

    def __call__(self, req, timeout=None):
        self.calls += 1
        if self.error:
            raise self.error
        return FakeResp(json.dumps(self.payload).encode())


def good(usage=True, text="我会先去看看那棵薄荷。"):
    p = {"choices": [{"message": {"content": text}}]}
    if usage:
        p["usage"] = {"prompt_tokens": 120, "completion_tokens": 40}
    return p


def cfg_file(d, *, price_in=2.0, price_out=8.0, attempts=20, total=5.0) -> str:
    path = os.path.join(d, "model.json")
    cfg = {"base_url": "http://127.0.0.1:9/v1", "model": "deepseek-chat",
           "api_key_env": "KAREN_MODEL_API_KEY",
           "pricing": {"in_cny_per_mtok": price_in, "out_cny_per_mtok": price_out,
                       "source": "test fixture"},
           "limits": {"max_attempts": attempts, "total_cny": total,
                      "max_in_tokens": 4000, "max_out_tokens": 1024}}
    json.dump(cfg, open(path, "w"))
    return path


def fresh():
    d = tempfile.mkdtemp(prefix="karen-meter-")
    # Every test gets its own ledger; the real one is machine-wide and must not
    # be touched by a test run.
    os.environ["KAREN_SPEND_DB"] = os.path.join(d, "spend.db")
    conn = ledger._connect(os.environ["KAREN_SPEND_DB"])
    ledger.grant(conn, "test", attempts=20, fen=500, note="unit test")
    conn.close()
    return d, Runtime(d, offline=True, fixture=True)


def teardown(d):
    shutil.rmtree(d, ignore_errors=True)


def with_caps(attempts: int, fen: int) -> None:
    """Replace the grant for the current ledger path."""
    path = os.environ["KAREN_SPEND_DB"]
    if os.path.exists(path):
        os.remove(path)
    conn = ledger._connect(path)
    ledger.grant(conn, f"test-{attempts}-{fen}", attempts=attempts, fen=fen)
    conn.close()


# ---------------------------------------------------------------- M1
def m1_price_required() -> str:
    d = tempfile.mkdtemp()
    try:
        p = os.path.join(d, "m.json")
        json.dump({"base_url": "x", "model": "y", "api_key_env": "Z"}, open(p, "w"))
        try:
            metering.load_config(p)
            raise AssertionError("a config without pricing was accepted")
        except core.ProviderUnavailable as e:
            assert "pricing" in str(e), e
        return "config without price refused"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- M2
def m2_attempt_cap() -> str:
    d, rt = fresh()
    old = urllib.request.urlopen
    try:
        cfg = metering.load_config(cfg_file(d, attempts=3, total=100.0))
        with_caps(3, 10000)
        urllib.request.urlopen = Transport(good())
        for i in range(3):
            r = metering.call(rt.store, rt.clock, cfg, "合成测试提示", "sk-test")
            assert r["status"] == "ok", r
        try:
            metering.call(rt.store, rt.clock, cfg, "合成测试提示", "sk-test")
            raise AssertionError("attempt 4 was allowed past a cap of 3")
        except core.BudgetExhausted:
            pass
        assert metering.attempts_used(rt.store) == 3
        return "stopped at the 3rd attempt"
    finally:
        urllib.request.urlopen = old
        teardown(d)


# ---------------------------------------------------------------- M3
def m3_money_cap() -> str:
    d, rt = fresh()
    old = urllib.request.urlopen
    try:
        # 4000 in * 200 CNY/M + 1024 out * 800 = 0.8 + 0.82 = 1.62 CNY worst case
        cfg = metering.load_config(cfg_file(d, price_in=200.0, price_out=800.0, total=2.0))
        with_caps(20, 200)
        urllib.request.urlopen = Transport(good())
        refused_at = None
        for i in range(1, 11):
            try:
                metering.call(rt.store, rt.clock, cfg, f"第 {i} 条", "sk-test")
            except core.BudgetExhausted:
                refused_at = i
                break
        assert refused_at is not None, "ten calls never hit the money cap"
        st = metering.spend(rt.store)
        assert st["used_fen"] <= st["limit_fen"], st
        return f"第 {refused_at} 次被拒，已用 {st['used_fen']}分 / {st['limit_fen']}分"
    finally:
        urllib.request.urlopen = old
        teardown(d)


# ---------------------------------------------------------------- M4
def m4_settles_actual() -> str:
    d, rt = fresh()
    old = urllib.request.urlopen
    try:
        cfg = metering.load_config(cfg_file(d))
        urllib.request.urlopen = Transport(good())
        r = metering.call(rt.store, rt.clock, cfg, "合成测试", "sk-test")
        # 120 in * 2 CNY/M + 40 out * 8 CNY/M = 0.00024 + 0.00032 = 0.00056 CNY
        assert r["cost_fen"] == 1, r          # ceil to one fen
        st = metering.spend(rt.store)
        assert st["used_fen"] == 1 and st["reserved_fen"] == 0, st
        return f"cost {r['cost_fen']}分, reservation released"
    finally:
        urllib.request.urlopen = old
        teardown(d)


# ---------------------------------------------------------------- M5
def m5_unknown_cost_kept() -> str:
    d, rt = fresh()
    old = urllib.request.urlopen
    try:
        cfg = metering.load_config(cfg_file(d))
        urllib.request.urlopen = Transport(good(usage=False))
        r = metering.call(rt.store, rt.clock, cfg, "合成测试", "sk-test")
        assert r["status"] == "unknown", r
        st = metering.spend(rt.store)
        assert st["unknown_fen"] > 0, st
        assert st["reserved_fen"] >= st["unknown_fen"], st
        return f"usage missing -> unknown {st['unknown_fen']}分 still held"
    finally:
        urllib.request.urlopen = old
        teardown(d)


# ---------------------------------------------------------------- M6
def m6_redaction() -> str:
    d, rt = fresh()
    try:
        out = rt.say("日记 这是私密句子不应该外发")
        item = rt.store.conn.execute("SELECT * FROM private_items").fetchone()
        body = open(item["path"], encoding="utf-8").read()
        for bad in ("这是私密句子不应该外发", body.strip()[:20], "sk-live-123456"):
            try:
                metering.redact_guard(rt.store, f"帮我总结：{bad}", "sk-live-123456")
                raise AssertionError(f"guard allowed {bad[:12]!r}")
            except core.Unauthorized:
                pass
        metering.redact_guard(rt.store, "一个房间里有书和薄荷", "sk-live-123456")
        return "private text and key refused; synthetic prompt allowed"
    finally:
        teardown(d)


# ---------------------------------------------------------------- M7
def m7_token_cap() -> str:
    d, rt = fresh()
    try:
        cfg = metering.load_config(cfg_file(d))
        huge = "字" * 5000
        try:
            metering.preflight(rt.store, cfg, huge)
            raise AssertionError("oversized input accepted")
        except core.Unauthorized as e:
            assert "token" in str(e), e
        ok = metering.preflight(rt.store, cfg, "短提示")
        return f"4000 上限生效（估算 {ok['estimated_in_tokens']}）"
    finally:
        teardown(d)


# ---------------------------------------------------------------- M8
def m8_no_text_in_log() -> str:
    d, rt = fresh()
    old = urllib.request.urlopen
    try:
        cfg = metering.load_config(cfg_file(d))
        secret_prompt = "合成提示：只包含测试环境的描述 ABCXYZ"
        urllib.request.urlopen = Transport(good(text="回复内容 QWERTY"))
        metering.call(rt.store, rt.clock, cfg, secret_prompt, "sk-test")
        payloads = [r["payload"] for r in rt.store.conn.execute("SELECT payload FROM events")]
        assert not any("ABCXYZ" in p for p in payloads), "prompt text entered the log"
        assert not any("QWERTY" in p for p in payloads), "reply text entered the log"
        assert not any("sk-test" in p for p in payloads), "key entered the log"
        return "log holds hashes and counts only"
    finally:
        urllib.request.urlopen = old
        teardown(d)


# ---------------------------------------------------------------- M9
def m9_failure_counts() -> str:
    d, rt = fresh()
    old = urllib.request.urlopen
    try:
        cfg = metering.load_config(cfg_file(d))
        urllib.request.urlopen = Transport(error=RuntimeError("connection reset"))
        r = metering.call(rt.store, rt.clock, cfg, "合成测试", "sk-test")
        assert r["status"] == "failed", r
        assert metering.attempts_used(rt.store) == 1, "a failed attempt was not counted"
        st = metering.spend(rt.store)
        assert st["reserved_fen"] == 0, st      # known zero spend: nothing was served
        return "failure counted as an attempt, budget released"
    finally:
        urllib.request.urlopen = old
        teardown(d)


def with_caps(attempts: int, fen: int) -> None:
    """Replace the grant for the current ledger path."""
    path = os.environ["KAREN_SPEND_DB"]
    if os.path.exists(path):
        os.remove(path)
    conn = ledger._connect(path)
    ledger.grant(conn, f"test-{attempts}-{fen}", attempts=attempts, fen=fen)
    conn.close()


# ---------------------------------------------------------------- M10
def m10_endpoint_allowlist() -> str:
    """Enabling the model must not mean enabling the internet."""
    import socket
    from karen import netblock
    netblock.install({("127.0.0.1", 7863)})
    refused = []
    for addr in [("127.0.0.1", 9999), ("1.1.1.1", 443), ("10.0.0.1", 80)]:
        s = socket.socket()
        try:
            s.settimeout(1)
            s.connect(addr)
            raise AssertionError(f"{addr} was allowed through the allowlist")
        except core.ProviderUnavailable:
            raise
        except Exception as e:                                  # noqa: BLE001
            refused.append(type(e).__name__)
        finally:
            s.close()
    assert refused == ["NetworkBlocked"] * 3, refused
    try:
        socket.getaddrinfo("example.com", 443)
        raise AssertionError("DNS for a non-allowlisted host was resolved")
    except netblock.NetworkBlocked:
        pass
    return "只放行 127.0.0.1:7863，其余连接与 DNS 均被拒"


# ---------------------------------------------------------------- M11
def m11_cap_survives_new_instance() -> str:
    """A different --state directory must not get a fresh allowance."""
    d, rt1 = fresh()
    old = urllib.request.urlopen
    try:
        with_caps(2, 10000)
        cfg = metering.load_config(cfg_file(d, attempts=20, total=100.0))
        urllib.request.urlopen = Transport(good())
        metering.call(rt1.store, rt1.clock, cfg, "第一次", "sk-test")
        rt2 = Runtime(d + "-second", offline=True, fixture=True)
        metering.call(rt2.store, rt2.clock, cfg, "第二次", "sk-test")
        rt3 = Runtime(d + "-third", offline=True, fixture=True)
        try:
            metering.call(rt3.store, rt3.clock, cfg, "第三次", "sk-test")
            raise AssertionError("a new state dir got a fresh allowance")
        except core.BudgetExhausted:
            pass
        assert rt3.store.conn.execute("SELECT COUNT(*) c FROM model_calls").fetchone()["c"] == 0
        return "第三个实例被同一额度拒绝，且未记账"
    finally:
        urllib.request.urlopen = old
        teardown(d)


def main():
    check("M1", "无价格不得调用", m1_price_required)
    check("M2", "attempt 上限硬停", m2_attempt_cap)
    check("M3", "金额上限硬停", m3_money_cap)
    check("M4", "按实际用量结算", m4_settles_actual)
    check("M5", "缺 usage 记为未知成本", m5_unknown_cost_kept)
    check("M6", "私密内容与密钥外发被拒", m6_redaction)
    check("M7", "输入 token 上限", m7_token_cap)
    check("M8", "日志不含提示与回复原文", m8_no_text_in_log)
    check("M9", "失败也计入 attempt", m9_failure_counts)
    check("M10", "只放行配置的端点", m10_endpoint_allowlist)
    check("M11", "换实例目录不能重置额度", m11_cap_survives_new_instance)
    n = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{n}/{len(RESULTS)} passed")
    with open(os.path.join(HERE, "metering_results.json"), "w") as f:
        json.dump([{"id": i, "ok": ok, "detail": d} for i, ok, d in RESULTS], f,
                  ensure_ascii=False, indent=1)
    return 0 if n == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
