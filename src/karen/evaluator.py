"""V0: a fixed, fully specified evaluator.

V0 is deliberately the simple baseline. It has no object-value vector and no
rule revision; it scores candidates from beliefs, information value and cost.
It exists so that V1 can later be compared against something that is not a straw
man: same context, same candidates, same budget.

Candidates are derived from what is actually on disk and in state, never from a
fixed file name. A manifest file is recognised by its *content* (lines that
record a line count for another file), so renaming alpha.md or index.txt does
not make the workspace opaque. Scoring keys on the candidate's `kind` and its
measured properties, not on an id string.
"""
from __future__ import annotations

import re

from .core import canon, sha256_text

VERSION = "v0.2.0"
# Component scales are all [-1, 1] except cost, which is [0, 1] and subtracted.
WEIGHTS = {"outcome": 0.55, "information": 0.30, "cost": 0.50, "risk": 0.40}

# "name 3 行" / "name: 3 lines" -- a line that claims a line count for a file.
MANIFEST_LINE = re.compile(r"^\s*(\S+)\s*[:=]?\s*(\d+)\s*(?:行|lines?)\b", re.I)


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def find_manifest(text: str) -> tuple[str, int] | None:
    """Return (referenced_name, claimed_lines) if this text is a manifest."""
    for line in text.splitlines():
        m = MANIFEST_LINE.match(line)
        if m:
            return m.group(1), int(m.group(2))
    return None


def candidates_from(state: dict, listing: list[dict], manifests: list[dict]) -> list[dict]:
    """`listing` is the directory read; `manifests` is one entry per file that
    parsed as a manifest: {"path", "ref", "claimed"}."""
    out: list[dict] = []
    stale = state.get("plans_stale", [])
    pending = state.get("plans_pending", [])
    beliefs = state.get("beliefs", [])

    if stale:
        p = stale[0]
        out.append({"id": f"review:{p['id']}", "kind": "review_stale", "plan_id": p["id"],
                    "subject": p["id"],
                    "question": f"计划「{p['title']}」的依据已被更正，保留、修改还是退出？",
                    "action": "replan", "target": "", "params": {},
                    "predicted_cost": 0.03, "trigger": f"plan_stale:{p['id']}",
                    "completion_test": "计划离开 stale 状态，并写明结论"})
    if pending:
        p = pending[0]
        out.append({"id": f"run:{p['id']}", "kind": "run_plan", "plan_id": p["id"],
                    "subject": p["id"],
                    "question": f"执行计划「{p['title']}」并检查完成条件。",
                    "action": "run_plan", "target": p.get("target") or "",
                    "params": {}, "predicted_cost": 0.05, "trigger": f"plan:{p['id']}",
                    "completion_test": p.get("completion_test") or "计划完成"})

    for m in manifests:
        # Already settled if an active belief names this manifest either as its
        # subject or in its claim. Matching the subject too is what makes a
        # belief recorded by another code path still suppress the re-check.
        known = any(b["status"] == "active"
                    and (b.get("subject") == m["path"] or m["path"] in b["claim"])
                    and ("不一致" in b["claim"] or "实际" in b["claim"]) for b in beliefs)
        out.append({"id": f"reconcile:{m['path']}", "kind": "reconcile_manifest",
                    "subject": m["path"],
                    "question": f"「{m['path']}」记录的 {m['ref']} 行数是否与实际一致？",
                    "action": "reconcile_manifest", "target": m["path"], "params": {},
                    "predicted_cost": 0.08, "trigger": f"manifest:{m['path']}",
                    "completion_test": "得到索引行数与实际行数的比较结果",
                    "already_known": known, "manifest": m})

    for f in listing[:3]:
        if f["dir"]:
            continue
        out.append({"id": f"inspect:{f['name']}", "kind": "inspect_file",
                    "subject": f["name"],
                    "question": f"读取 {f['name']} 并记录摘要与行数。",
                    "action": "read", "target": f"path:{f['name']}", "params": {},
                    "predicted_cost": 0.04, "trigger": f"file:{f['name']}",
                    "completion_test": "得到该文件的一次新观测"})

    out.append({"id": "rest", "kind": "rest", "subject": None,
                "question": "现在不采取任何行动。", "action": "rest", "target": "",
                "params": {}, "predicted_cost": 0.0, "trigger": "always",
                "completion_test": "无动作"})
    return out


def score(cand: dict, state: dict) -> dict:
    """Deterministic component scores keyed on kind and measured properties.

    `already_known` is how a belief changes the decision: repeating a check that
    already settled the question carries no new information, so its information
    term collapses. That is the whole mechanism, and it is stated here rather
    than hidden in a lookup table of candidate ids.
    """
    k = cand["kind"]
    if k == "rest":
        comp = {"outcome": 0.0, "information": 0.0, "cost": 0.0, "risk": 0.0}
    elif k == "review_stale":
        comp = {"outcome": 0.55, "information": 0.25, "cost": cand["predicted_cost"],
                "risk": 0.02}
    elif k == "run_plan":
        # A plan that has already failed twice is not worth a third identical try.
        tries = cand.get("tries", 0)
        comp = {"outcome": 0.45 * (0.4 ** min(tries, 2)), "information": 0.10,
                "cost": cand["predicted_cost"], "risk": 0.02 + 0.05 * min(tries, 2)}
    elif k == "reconcile_manifest":
        info = 0.05 if cand.get("already_known") else 0.55
        comp = {"outcome": 0.30, "information": info,
                "cost": cand["predicted_cost"], "risk": 0.02}
    elif k == "inspect_file":
        comp = {"outcome": 0.10, "information": 0.35, "cost": cand["predicted_cost"],
                "risk": 0.0}
    else:
        comp = {"outcome": 0.0, "information": 0.0, "cost": cand["predicted_cost"],
                "risk": 0.0}

    total = (WEIGHTS["outcome"] * comp["outcome"]
             + WEIGHTS["information"] * comp["information"]
             - WEIGHTS["cost"] * comp["cost"]
             - WEIGHTS["risk"] * comp["risk"])
    return {"components": comp, "total": round(_clip(total), 6)}


def compare(state: dict, candidates: list[dict]) -> dict:
    scored = []
    for c in candidates:
        s = score(c, state)
        scored.append({"candidate": c, **s})
    scored.sort(key=lambda x: (-x["total"], x["candidate"]["id"]))
    best = scored[0]
    tie = len(scored) > 1 and abs(scored[1]["total"] - best["total"]) < 1e-9
    return {
        "evaluator_version": VERSION,
        "weights": WEIGHTS,
        "scored": [{"id": s["candidate"]["id"], "kind": s["candidate"]["kind"],
                    "total": s["total"], "components": s["components"],
                    "already_known": bool(s["candidate"].get("already_known"))}
                   for s in scored],
        "selected": best["candidate"]["id"],
        "selected_detail": best["candidate"],
        "tie": tie,
        "tie_break": "candidate id ascending" if tie else None,
    }


def context_digest(ctx: dict) -> str:
    """A digest of exactly what the decision saw. Two decisions that differ only
    in a belief the policy does not read must hash the same, which is how a
    reviewer can tell whether a state actually entered the choice."""
    return sha256_text(canon({k: ctx[k] for k in sorted(ctx)
                              if k in ("state_version", "beliefs", "candidates",
                                       "resource_view", "evaluator_version")}))
