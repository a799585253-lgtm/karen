"""Real cost, real stop.

Rules this module enforces, in order:

  1. No price, no call. A price is only accepted when the operator supplies it
     and states where it came from. A guessed price is worse than no call,
     because it produces a budget that looks enforced and is not.
  2. Reserve before the request, settle after it. The reservation is the
     worst case (max input + max output at the declared price), so a call can
     never start that the budget could not cover.
  3. An attempt is counted whether it succeeds, fails or times out. Twenty
     attempts is twenty attempts.
  4. Missing usage is an unknown cost, not a free call. The reservation stays
     held and the budget shows it as unknown.
  5. Nothing is written to the log except hashes and counts. Prompts and
     replies may contain the operator's data; the ledger is not the place for it.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.request

from . import spend as ledger
from .core import (BudgetExhausted, Clock, ProviderUnavailable, Unauthorized,
                   canon, new_id, sha256_text)
from .store import Store

PERIOD = "model-cny-fen"


def load_config(path: str | None) -> dict:
    """A config is a JSON file the operator writes. Missing fields are fatal."""
    if not path or not os.path.exists(path):
        raise ProviderUnavailable(
            "model config missing",
            detail={"expected": "--model-config <file> with base_url, model, "
                                "api_key_env, pricing{in_cny_per_mtok,out_cny_per_mtok,source}"})
    cfg = json.load(open(path, encoding="utf-8"))
    for k in ("base_url", "model", "api_key_env"):
        if not cfg.get(k):
            raise ProviderUnavailable(f"model config missing {k}")
    pricing = cfg.get("pricing") or {}
    for k in ("source",):
        if not pricing.get(k) or str(pricing.get(k)).startswith("REPLACE"):
            raise ProviderUnavailable(
                f"pricing.{k} missing or unset",
                detail={"note": "no price means no call; see docs/MODEL_SETUP.md"})
    for k in ("in_cny_per_mtok", "out_cny_per_mtok"):
        v = pricing.get(k)
        # null is the dangerous case: it silently becomes a zero price and the
        # budget then looks enforced while every call settles at 0 fen.
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
            raise ProviderUnavailable(
                f"pricing.{k} must be a positive number",
                detail={"got": v, "note": "an unset price is not a free price"})
    limits = cfg.get("limits") or {}
    cfg["limits"] = {
        # enforce=False lifts the money/attempt stops at the operator's request.
        # Every row is still written: the ledger is bookkeeping, not a brake, and
        # an audit that cannot see the calls is worse than one that can.
        "enforce": bool(limits.get("enforce", True)),
        "max_attempts": int(limits.get("max_attempts", 20)),
        "total_fen": int(round(float(limits.get("total_cny", 5.0)) * 100)),
        "max_in_tokens": int(limits.get("max_in_tokens", 4000)),
        "max_out_tokens": int(limits.get("max_out_tokens", 1024)),
    }
    return cfg


def estimate_tokens(text: str) -> int:
    """Conservative on purpose. CJK is roughly one token per character; ASCII
    about a quarter. Over-estimating makes the input cap safe."""
    n = 0.0
    for ch in text:
        n += 1.0 if ord(ch) > 127 else 0.25
    return max(1, int(math.ceil(n)))


def worst_case_fen(cfg: dict) -> int:
    lim = cfg["limits"]
    p = cfg["pricing"]
    cost = (lim["max_in_tokens"] * p["in_cny_per_mtok"]
            + lim["max_out_tokens"] * p["out_cny_per_mtok"]) / 1_000_000
    return max(1, int(math.ceil(cost * 100)))


def ensure_budget(store: Store, cfg: dict) -> None:
    limit = cfg["limits"]["total_fen"]
    with store.tx() as c:
        row = c.execute("SELECT * FROM budget WHERE period=?", (PERIOD,)).fetchone()
        if row is None:
            c.execute("INSERT INTO budget(period,limit_u,used_u,reserved_u)"
                      " VALUES(?,?,0,0)", (PERIOD, limit))
        elif row["limit_u"] != limit:
            # The cap is part of the grant; changing config does not silently
            # raise a budget that already has spend against it.
            if limit < row["used_u"]:
                raise BudgetExhausted("configured cap is below money already spent",
                                      detail={"spent_fen": row["used_u"], "cap": limit})
            c.execute("UPDATE budget SET limit_u=? WHERE period=?", (limit, PERIOD))


def add_spend(store: Store, fen: int) -> None:
    """Record real spend when no reservation is held (budget enforce off).
    Without this the counter would read zero while calls were being made."""
    with store.tx() as c:
        # The table's CHECK requires used+reserved <= limit, so a limit that is
        # below the spend has to grow with it. With the brake off the limit is
        # a running total, not a ceiling -- the column still means "money spent".
        c.execute("INSERT INTO budget(period,limit_u,used_u,reserved_u) VALUES(?,?,?,0)"
                  " ON CONFLICT(period) DO UPDATE SET"
                  " used_u=used_u+excluded.used_u,"
                  " limit_u=MAX(limit_u, used_u+excluded.used_u)",
                  (PERIOD, fen, fen))


def attempts_used(store: Store) -> int:
    """Machine-wide, not per instance: the cap is on the grant, not on a folder."""
    return spend(store)["attempts"]


def guess_instance(store: Store) -> str:
    r = store.conn.execute("SELECT value FROM meta WHERE key='instance_id'").fetchone()
    if r:
        return r["value"]
    return str(store.conn.execute("SELECT value FROM meta WHERE key='root'").fetchone()
               and "unknown" or "unknown")


def spend(store: Store, path: str | None = None) -> dict:
    """The instance view of the machine-wide ledger. Same numbers, shared cap."""
    conn = ledger.connect(path)
    try:
        s = ledger.summary(conn)
    finally:
        conn.close()
    return {"limit_fen": s["fen_cap"], "used_fen": s["used_fen"],
            "reserved_fen": s["held_fen"], "unknown_fen": s["unknown_fen"],
            "attempts": s["attempts"], "attempt_cap": s["cap"],
            "grant": s.get("grant")}


def _old_spend_from_instance(store: Store) -> dict:
    r = store.conn.execute("SELECT * FROM budget WHERE period=?", (PERIOD,)).fetchone()
    if r is None:
        return {"limit_fen": 0, "used_fen": 0, "reserved_fen": 0, "unknown_fen": 0}
    # A held reservation whose call reported no usage is an unknown cost. It
    # stays reserved, so it keeps counting against the cap instead of reading
    # as zero. No extra status is needed: the model_calls row says "unknown".
    unknown = store.conn.execute(
        "SELECT COALESCE(SUM(r.units),0) u FROM reservations r"
        " JOIN model_calls m ON m.reservation=r.id"
        " WHERE r.period=? AND r.status='held' AND m.status='unknown'",
        (PERIOD,)).fetchone()["u"]
    return {"limit_fen": r["limit_u"], "used_fen": r["used_u"],
            "reserved_fen": r["reserved_u"], "unknown_fen": int(unknown)}


# ---------------------------------------------------------------- guards
def redact_guard(store: Store, prompt: str, key_value: str | None) -> None:
    """Refuse to transmit private material or the credential itself."""
    if key_value and key_value in prompt:
        raise Unauthorized("prompt contains the API key")
    for r in store.conn.execute("SELECT path,title FROM private_items"):
        if r["title"] and r["title"] in prompt:
            raise Unauthorized("prompt references a private item",
                               detail={"item": r["title"]})
        try:
            body = open(r["path"], encoding="utf-8").read()
        except OSError:
            continue
        snippet = body.strip()[:40]
        if snippet and snippet in prompt:
            raise Unauthorized("prompt contains private content")


def preflight(store: Store, cfg: dict, prompt: str) -> dict:
    """Checks only. Reserving is a separate step, so a dry run costs nothing."""
    lim = cfg["limits"]
    est = estimate_tokens(prompt)
    if est > lim["max_in_tokens"]:
        raise Unauthorized("input exceeds the declared token cap",
                           detail={"estimated": est, "cap": lim["max_in_tokens"]})
    st = spend(store)
    need = worst_case_fen(cfg)
    if st["attempts"] >= st["attempt_cap"]:
        raise BudgetExhausted("attempt cap reached",
                              detail={"attempts": st["attempts"], "cap": st["attempt_cap"]})
    if st["used_fen"] + st["reserved_fen"] + need > st["limit_fen"]:
        raise BudgetExhausted("reservation would exceed the money cap",
                              detail={"need_fen": need, **st})
    return {"estimated_in_tokens": est, "reserve_fen": need,
            "attempts_used": st["attempts"], **st}


# ---------------------------------------------------------------- call
def call(store: Store, clock: Clock, cfg: dict, prompt: str,
         key_value: str) -> dict:
    """One metered attempt. Every path writes exactly one model_calls row."""
    info = preflight(store, cfg, prompt)
    redact_guard(store, prompt, key_value)

    # One reservation, machine-wide, taken before the request leaves.
    conn = ledger.connect()
    try:
        try:
            gid, rid = ledger.begin(conn, guess_instance(store), cfg["model"],
                                    info["reserve_fen"])
        except ledger.Exhausted as e:
            raise BudgetExhausted(str(e), detail={"ledger": ledger.summary(conn)})
    finally:
        conn.close()
    attempt = info["attempts_used"] + 1
    started = clock.now()
    payload = {
        "model": cfg["model"],
        "max_tokens": cfg["limits"]["max_out_tokens"],
        "temperature": 0.7,
        "messages": [{"role": "user", "content": prompt}],
    }
    # The first wiring target is a plain-chat configuration: this model reports
    # only_reasoning=true, so ask the gateway to switch thinking off explicitly
    # rather than letting the default effort consume the output budget.
    if cfg.get("thinking") == "disabled":
        payload["thinking"] = {"type": "disabled"}
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions", body,
        {"Content-Type": "application/json",
         "Authorization": f"Bearer {key_value}"})

    status, err, in_tok, out_tok, text = "failed", None, None, None, ""
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:      # noqa: S310
            data = json.loads(resp.read())
        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        in_tok = usage.get("prompt_tokens")
        out_tok = usage.get("completion_tokens")
        if in_tok is None or out_tok is None:
            status = "unknown"
            err = "provider returned no usage; cost is not knowable"
        else:
            status = "ok"
    except urllib.error.HTTPError as e:
        err = f"HTTP {e.code}"
    except Exception as e:                                         # noqa: BLE001
        err = f"{type(e).__name__}: {str(e)[:120]}"

    cost = None
    if status == "ok":
        p = cfg["pricing"]
        cost = int(math.ceil(
            (in_tok * p["in_cny_per_mtok"] + out_tok * p["out_cny_per_mtok"]) / 1_000_000 * 100))

    with store.tx() as c:
        c.execute("INSERT INTO model_calls(at,provider,model,attempt_no,in_tokens,out_tokens,"
                  "cost_fen,status,error,request_sha,response_sha,reservation)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (started, "deepseek", cfg["model"], attempt, in_tok, out_tok, cost,
                   status, err, sha256_text(prompt), sha256_text(text) if text else None,
                   rid))
        store.append("model_call", "gateway", "external_observation",
                     {"provider": "deepseek", "model": cfg["model"], "attempt": attempt,
                      "in_tokens": in_tok, "out_tokens": out_tok, "cost_fen": cost,
                      "status": status, "error": err,
                      "request_sha": sha256_text(prompt)}, conn=c)

    # Close the machine-wide reservation. Unknown cost keeps its hold.
    conn = ledger.connect()
    try:
        ledger.finish(conn, rid, status=status, in_tokens=in_tok, out_tokens=out_tok,
                      cost_fen=cost, error=err)
    finally:
        conn.close()

    return {"attempt": attempt, "status": status, "text": text, "error": err,
            "in_tokens": in_tok, "out_tokens": out_tok, "cost_fen": cost,
            "reservation": rid}
