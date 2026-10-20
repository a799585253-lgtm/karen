#!/usr/bin/env python3
"""外发载荷政策：能发什么、能发多少、私人内容怎么挡住。

纯离线，不联网、不花钱。每个用例都直接对 payload.build 的输出做断言，
而不是对它的意图做断言。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import payload                      # noqa: E402
from karen.runtime import Runtime              # noqa: E402

R = []
PRIVATE_TEXT = "我的日记：门锁密码 889900，别告诉任何人。"
FILE_TEXT = "私人备忘：银行卡尾号 4321。"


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
    d = tempfile.mkdtemp(prefix="karen-payload-")
    os.environ["KAREN_SPEND_DB"] = os.path.join(d, "spend.db")
    return d, Runtime(d, offline=True, fixture=False)


# ---------------------------------------------------------------- P1
def classes_are_explicit() -> str:
    d, rt = fresh()
    try:
        rt.store.append("user_message", "user", "human_testimony", {"text": "你好"})
        rt.store.append("assistant_message", "karen", "self_report", {"text": "在。"})
        rt.store.append("notice", "karen", "self_report", {"text": "通知不该进对话"})
        out = payload.build(rt.store, "刚才在干什么", kind="reply",
                            decision="回答", evidence="无")
        cls = [b["class"] for b in out["blocks"]]
        assert cls[0] == "current_user", cls
        assert "recent_turns" in cls and "activity_digest" not in cls, cls
        assert out["manifest"]["chars"] == len(out["prompt"])
        assert "通知不该进对话" not in out["prompt"]
        return f"类别 {cls}"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P2
def private_turns_never_leave() -> str:
    d, rt = fresh()
    try:
        rt.store.append("user_message", "user", "human_testimony",
                        {"text": PRIVATE_TEXT, "private": True})
        rt.store.append("assistant_message", "karen", "self_report",
                        {"text": "我不会说出去。", "visibility": "private"})
        rt.store.append("user_message", "user", "human_testimony", {"text": "公开的一句"})
        out = payload.build(rt.store, "接着说", kind="reply")
        assert PRIVATE_TEXT not in out["prompt"]
        assert "我不会说出去" not in out["prompt"]
        assert "公开的一句" in out["prompt"]
        return "私人条目未进入外发文本，公开条目保留"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P3
def caps_are_enforced() -> str:
    d, rt = fresh()
    try:
        for i in range(20):
            rt.store.append("user_message", "user", "human_testimony", {"text": f"第{i}句"})
            rt.store.append("assistant_message", "karen", "self_report", {"text": f"回{i}"})
        out = payload.build(rt.store, "现在呢", kind="reply")
        assert "第0句" not in out["prompt"], "最旧的对话没有被裁掉"
        assert "第19句" in out["prompt"]
        turns = next(b for b in out["blocks"] if b["class"] == "recent_turns")
        n = turns["text"].count("\n") + 1
        assert n <= payload.DEFAULT_POLICY["max_messages"], n
        # 字符上限：把预算调小，机制必须丢历史并标记（默认 8×300 字不会触顶）
        for i in range(8):
            rt.store.append("user_message", "user", "human_testimony",
                            {"text": f"{i}" + "长" * 300})
        big = payload.build(rt.store, "现在呢", kind="reply",
                            policy={"max_chars": 800})
        assert big["manifest"]["dropped_turns"] > 0 or big["manifest"]["truncated"], \
            big["manifest"]
        assert big["manifest"]["chars"] <= 800 + 400, big["manifest"]["chars"]
        return f"最近 {n} 条，上限 {payload.DEFAULT_POLICY['max_messages']}；超长被截断"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P4
def no_files_paths_or_ledger() -> str:
    d, rt = fresh()
    try:
        rt.workspace.execute("write", "notes/private.md", {"content": FILE_TEXT})
        rt.store.append("user_message", "user", "human_testimony", {"text": "看看文件"})
        out = payload.build(rt.store, "总结一下", kind="understand")
        for bad in (FILE_TEXT, "银行卡", "spend.db", "/home/", "notes/private.md"):
            assert bad not in out["prompt"], f"外发了 {bad!r}"
        return "无文件内容、无路径、无账本"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P5
def preview_matches_what_is_sent() -> str:
    d, rt = fresh()
    try:
        rt.store.append("user_message", "user", "human_testimony", {"text": "在吗"})
        rt.store.append("assistant_message", "karen", "self_report", {"text": "在。"})
        a = payload.build(rt.store, "刚才在干什么", kind="reply", decision="回答")
        b = payload.build(rt.store, "刚才在干什么", kind="reply", decision="回答")
        assert a["prompt"] == b["prompt"] and a["manifest"]["sha256"] == b["manifest"]["sha256"]
        before = rt.store.conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
        payload.build(rt.store, "只预览", kind="reply")
        after = rt.store.conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
        assert before == after, "预览写了事件"
        return f"同一输入 sha 一致（{a['manifest']['sha256'][:10]}），预览零写入"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P6
def room_state_whitelist() -> str:
    d, rt = fresh()
    try:
        rt.life.world._set_state("plant_mint",
                                 {**rt.life.world.get("plant_mint")["state"],
                                  "moisture": 2, "secret_note": "不要发"})
        out = payload.build(rt.store, "房间怎么样", kind="understand")
        assert "moisture=2" in out["prompt"]
        assert "不要发" not in out["prompt"] and "secret_note" not in out["prompt"]
        return "只带白名单字段（moisture/read/pages/solved/arranged）"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P7
def kernel_survives_history_pressure() -> str:
    """历史很长时，先保证决定与核对结论完整，再丢历史。"""
    d, rt = fresh()
    try:
        for i in range(8):
            rt.store.append("user_message", "user", "human_testimony",
                            {"text": f"{i}:" + "史" * 300})
            rt.store.append("assistant_message", "karen", "self_report",
                            {"text": f"答{i}:" + "史" * 300})
        decision = "接受并已完成（产物 out/summary-001.md，验收通过：三条要点与材料一致）"
        evidence = "核对结论：上次浇水记录为 water.excess，只支持「浇多了」"
        out = payload.build(rt.store, "长" * 400, kind="reply",
                            decision=decision, evidence=evidence,
                            understanding="用户要她总结材料")
        text = out["prompt"]
        assert decision in text, "决定被截掉了"
        assert evidence in text, "核对结论被截掉了"
        assert out["blocks"][0]["class"] == "current_user"
        assert any(b["class"] == "kernel" for b in out["blocks"])
        assert out["manifest"]["dropped_turns"] > 0, out["manifest"]
        return (f"决定与核对完整保留；历史丢了 {out['manifest']['dropped_turns']} 条，"
                f"总 {out['manifest']['chars']} 字")
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- P8
def impossible_required_fields_fail_loudly() -> str:
    """必需内容放不下时必须报错，而不是发一份缺决定的请求。"""
    d, rt = fresh()
    try:
        huge = "决" * 3000
        try:
            payload.build(rt.store, "你好", kind="reply", decision=huge,
                          policy={"max_chars": 200})
        except payload.PayloadTooLarge as e:
            assert e.need > e.budget
            return f"明确失败：{e}"
        raise AssertionError("没有抛 PayloadTooLarge，却生成了请求")
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


def main():
    check("P1", "类别显式且通知不进对话", classes_are_explicit)
    check("P2", "私人条目不外发", private_turns_never_leave)
    check("P3", "条数与字符上限生效", caps_are_enforced)
    check("P4", "不含文件/路径/账本", no_files_paths_or_ledger)
    check("P5", "预览与实发一致且零写入", preview_matches_what_is_sent)
    check("P6", "房间状态只带白名单字段", room_state_whitelist)
    check("P7", "内核依据不被历史挤掉", kernel_survives_history_pressure)
    check("P8", "必需内容放不下时明确失败", impossible_required_fields_fail_loudly)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    json.dump([{"id": i, "ok": ok, "detail": de} for i, ok, de in R],
              open(os.path.join(HERE, "payload_results.json"), "w"),
              ensure_ascii=False, indent=1)
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
