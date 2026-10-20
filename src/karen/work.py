"""Real delegation: another call does the work, and the result is checked.

Three things make this not a script:

  the decision   comes from `will.decide` against her current state, so a
                 request can be declined or renegotiated
  the work       is produced by an actual model call against actual files
  the check      is done on the artifact by this process, not by asking the
                 worker whether it succeeded

A failed check is reported as a failure. There is one retry with a sharper
instruction; after that she says what went wrong instead of pretending.
"""
from __future__ import annotations

import json
import os
import re

from . import agents, core, metering, verify_work, will
from .core import new_id

WORKER_PROMPT = """你在替另一个系统完成一项具体工作。只输出成品本身，不要解释你在做什么。

任务：{task}

要求：
- 用中文
- 恰好 3 条要点，每条以 "- " 开头，每条不超过 40 字
- 不要标题、不要前言、不要总结段

材料：
{material}"""

FIX_PROMPT = """上一次的输出不合格：{why}

重做，严格遵守格式：
{task}

材料：
{material}"""

EXPLAIN_PROMPT = """把这次工作如实告诉用户，不超过 120 字。

任务：{task}
是否承接：{verdict}（理由：{reason}）
产物：{path}
自查结果：{check}
{note}

如果自查没通过，要明说没通过，不要讲成完成。"""


def _material(rt, target: str | None, limit: int = 1200) -> tuple[str, str | None]:
    """Read source material through the workspace, never around it."""
    if not target:
        return "", None
    try:
        r = rt.workspace.execute("read", target)
        return (r.get("text") or "")[:limit], None
    except Exception as e:                                    # noqa: BLE001
        return "", f"{type(e).__name__}: {e}"


def _check(text: str) -> tuple[bool, str]:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    bullets = [ln for ln in lines if ln.startswith("- ")]
    if not bullets:
        return False, "没有以 - 开头的要点"
    if len(bullets) < 3:
        return False, f"只有 {len(bullets)} 条要点"
    if any(len(b) < 6 for b in bullets):
        return False, "有条目内容过短"
    if any(k in text for k in ("作为一个", "抱歉", "无法完成")):
        return False, "输出里含有回避性表述"
    return True, f"{len(bullets)} 条要点，共 {len(text)} 字"


def _reviewer(store, clock, cfg, key):
    """A second opinion, recorded as a witness rather than an authority."""
    def review(text: str, source: str, reqs: list) -> dict:
        prompt = ("检查下面这份总结是否忠于材料。只输出 JSON："
                  '{"ok": true/false, "reason": "<不超过 60 字>"}\n\n'
                  f"要求：{reqs}\n\n材料：\n{source[:900]}\n\n总结：\n{text[:600]}")
        r = metering.call(store, clock, cfg, prompt, key)
        body = (r.get("text") or "").strip()
        m = re.search(r"\{.*\}", body, re.S)
        if not m:
            return {"ok": None, "reason": "审查者没有给出可解析的结论",
                    "raw": body[:120]}
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            return {"ok": None, "reason": "审查者输出不是合法 JSON", "raw": body[:120]}
        return {"ok": bool(obj.get("ok")), "reason": str(obj.get("reason") or "")[:120]}
    return review


def _call(store, clock, cfg, prompt, key, limiter):
    """Every work-side request goes through here, so the per-turn cap is real."""
    if limiter is not None and not limiter.take():
        raise core.CallLimitExceeded("本轮调用上限已到")
    return metering.call(store, clock, cfg, prompt, key)


def _is_path_target(target: str | None) -> bool:
    t = (target or "").strip()
    return bool(t) and ("/" in t or "." in t)


def run(rt, cfg: dict, key: str, request: str, target: str | None, *,
        allow_file_text: bool = True, file_char_limit: int = 1200,
        limiter=None, allow_retry: bool = True) -> dict:
    clock = rt.clock
    store = rt.store
    calls = {"n": 0}

    def ask(prompt: str):
        r = _call(store, clock, cfg, prompt, key, limiter)
        calls["n"] += 1
        return r

    rt.store.append("user_message", "user", "human_testimony",
                    {"text": request[:400], "target": target}, episode="work")

    avail = {o["id"] for o in rt.life.world.objects() if rt.life.world.actions_for(o["id"])}
    d = will.decide(store, clock, request=request, target=target, cost_units=3,
                    available=avail)
    if d["verdict"] != "accept":
        return {"verdict": d["verdict"], "reason": d["reason"],
                "path": None, "check": "未执行", "text": "", "calls": 0}

    # 执行层的数据边界：没有文件正文授权就不读、不发、不调用。
    if _is_path_target(target) and not allow_file_text:
        store.append("notice", "karen", "self_report",
                     {"kind": "work_blocked", "text": "工作目标需要读文件正文，"
                      "这一类别不在已批准的外发范围内", "target": target},
                     episode="work")
        return {"verdict": "accept", "reason": d["reason"], "ok": False,
                "path": None, "check": "未执行（缺少文件正文外发授权）",
                "text": "", "calls": 0, "blocked": "file_text"}

    from . import selfstate
    cm = selfstate.add_commitment(store, f"完成：{request[:60]}", clock)

    material, err = _material(rt, target, file_char_limit)
    if err:
        # A missing source is a real failure, not a reason to invent content.
        # She says what she needs instead of producing something empty.
        ex = ask(EXPLAIN_PROMPT.format(task=request[:300], verdict=d["verdict"],
                                       reason=d["reason"], path="（无）",
                                       check=f"材料读取失败：{err}",
                                       note="需要一个可读的文件路径"))
        store.conn.execute(
            "INSERT INTO delegations(id,agent,task,status,verdict,attempts,cost_units,created_at,ended_at)"
            " VALUES(?,?,?,?,?,0,0,?,?)",
            (new_id("dlg"), "summarizer", request[:300], "abandoned", d["verdict"],
             clock.now(), clock.now()))
        selfstate.close_commitment(store, cm, "failed", clock)
        return {"verdict": "accept", "reason": d["reason"], "path": None,
                "check": f"材料读取失败：{err}", "text": "", "attempts": 0,
                "explain": (ex["text"] or "").strip(), "ok": False}

    agents.register(store, "summarizer", "text",
                    {"declared": "能把材料压成三条要点", "domain": "workspace"})
    did = new_id("dlg")
    store.conn.execute(
        "INSERT INTO delegations(id,agent,task,status,verdict,attempts,cost_units,created_at)"
        " VALUES(?,?,?,?,?,0,0,?)",
        (did, "summarizer", request[:300], "running", "accept", clock.now()))

    task = (request or "")[:300]

    def reviewer(text: str, source: str, reqs: list) -> dict:
        prompt = ("检查下面这份总结是否忠于材料。只输出 JSON："
                  '{"ok": true/false, "reason": "<不超过 60 字>"}\n\n'
                  f"要求：{reqs}\n\n材料：\n{source[:900]}\n\n总结：\n{text[:600]}")
        try:
            r = ask(prompt)
        except core.CallLimitExceeded:
            return {"ok": None, "reason": "本轮调用上限已到，未做审查"}
        body = (r.get("text") or "").strip()
        m = re.search(r"\{.*\}", body, re.S)
        if not m:
            return {"ok": None, "reason": "审查者没有给出可解析的结论", "raw": body[:120]}
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            return {"ok": None, "reason": "审查者输出不是合法 JSON", "raw": body[:120]}
        return {"ok": bool(obj.get("ok")), "reason": str(obj.get("reason") or "")[:120]}

    try:
        out = ask(WORKER_PROMPT.format(task=task, material=material))
    except core.CallLimitExceeded:
        selfstate.close_commitment(store, cm, "failed", clock)
        store.conn.execute(
            "UPDATE delegations SET status='abandoned', ended_at=? WHERE id=?",
            (clock.now(), did))
        return {"verdict": "accept", "reason": d["reason"], "path": None,
                "check": "本轮调用上限已到，工作没有开始", "text": "",
                "ok": False, "calls": calls["n"], "limit": True}

    text = (out["text"] or "").strip()
    res = verify_work.check(text, material, task, reviewer=reviewer)
    attempts = 1

    if res["verdict"] != "pass" and allow_retry:
        why = verify_work.describe(res)
        try:
            out2 = ask(FIX_PROMPT.format(why=why, task=task, material=material))
        except core.CallLimitExceeded:
            res["retry_skipped"] = "本轮调用上限已到，未返修"
            out2 = None
        if out2 is not None:
            attempts = 2
            t2 = (out2["text"] or "").strip()
            res2 = verify_work.check(t2, material, task, reviewer=reviewer)
            if res2["verdict"] == "pass":
                text, res = t2, res2
            else:
                text = t2 or text
                res = res2
                res["first_attempt"] = why

    ok = res["verdict"] == "pass"
    why = verify_work.describe(res) if ok else verify_work.describe(res)

    path = None
    if ok:
        n = store.conn.execute("SELECT COUNT(*) c FROM artifacts").fetchone()["c"] + 1
        path = f"out/summary-{n:03d}.md"
        rt.workspace.execute("write", path, {"content": text}, intent_key=f"work:{did}")
        store.conn.execute(
            "UPDATE delegations SET status='accepted', artifact=?, attempts=?, ended_at=?"
            " WHERE id=?", (path, attempts, clock.now(), did))
    else:
        store.conn.execute(
            "UPDATE delegations SET status='rejected', attempts=?, ended_at=? WHERE id=?",
            (attempts, clock.now(), did))
        # A failed commissioned task is a capability fact, not a mood.
        store.conn.execute(
            "INSERT INTO capabilities(name,kind,declared,ok,fail) VALUES(?,?,'{}',0,1)"
            " ON CONFLICT(name) DO UPDATE SET fail=fail+1",
            ("summarizer", "text"))

    selfstate.close_commitment(store, cm, "done" if ok else "failed", clock)
    note = "产物已写入工作区。" if ok else "没有产出可用成品。"
    try:
        ex = ask(EXPLAIN_PROMPT.format(task=task, verdict=d["verdict"],
                                       reason=d["reason"], path=path or "（无）",
                                       check=why, note=note))
        explain = (ex["text"] or "").strip()
    except core.CallLimitExceeded:
        explain = (f"任务{'完成' if ok else '未完成'}：{path or '没有产物'}；{why}")
    return {"verdict": d["verdict"], "reason": d["reason"], "path": path,
            "check": why, "ok": ok,
            "attempts": attempts, "text": text, "verification": res,
            "explain": explain, "calls": calls["n"],
            "cost_calls": calls["n"]}
