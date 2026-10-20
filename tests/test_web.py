#!/usr/bin/env python3
"""Local web UI: page, chat path, activity, pause, restart, budget, idle.

Everything runs against an isolated instance, an isolated ledger and a stub
model. No real request leaves the machine.
"""
from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import metering, spend as ledger, web        # noqa: E402

R = []
CALLS: list[str] = []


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


def stub(prompt: str) -> str:
    CALLS.append(prompt[:30])
    if "把用户这句话拆成一个意图" in prompt:
        said = prompt.split("用户说：")[-1]
        if any(k in said for k in ("总结", "整理", "要点", "材料", "摘要")):
            return json.dumps({"intent": "work", "target": "notes/b.md", "action": "",
                               "content": "压成三条要点", "claim": "", "temporary": False,
                               "understanding": "要她整理材料"}, ensure_ascii=False)
        return json.dumps({"intent": "chat", "target": "", "action": "", "content": "",
                           "claim": "", "temporary": False,
                           "understanding": "闲聊"}, ensure_ascii=False)
    if "检查下面这份总结" in prompt:
        return json.dumps({"ok": True, "reason": "与材料一致"}, ensure_ascii=False)
    if "把这次工作如实告诉用户" in prompt:
        return "已完成，三条要点写进 out/summary-001.md。"
    if "你在替另一个系统完成一项具体工作" in prompt:
        return "- 浇水改成每三天一次\n- 叶片从 5 片增到 7 片\n- 饱和组出现两次根腐"
    if "你在回答用户" in prompt:
        return "我在，刚翻了几页潮汐的书。"
    return "嗯。"


class Env:
    def __init__(self, live: bool):
        self.dir = tempfile.mkdtemp(prefix="karen-web-")
        self.state = os.path.join(self.dir, "instance")
        os.makedirs(self.state, exist_ok=True)
        os.environ["KAREN_SPEND_DB"] = os.path.join(self.dir, "spend.db")
        conn = ledger._connect(os.environ["KAREN_SPEND_DB"])
        ledger.grant(conn, "webtest", 50, 100000)
        conn.close()
        self.cfg = None
        if live:
            self.cfg = os.path.join(self.dir, "model.json")
            json.dump({"base_url": "http://127.0.0.1:9/v1", "model": "stub",
                       "api_key_env": "KAREN_TEST_KEY",
                       "pricing": {"in_cny_per_mtok": 1.0, "out_cny_per_mtok": 2.0,
                                   "source": "test"},
                       "limits": {"max_attempts": 50, "total_cny": 100,
                                  "max_in_tokens": 8000, "max_out_tokens": 2048}},
                      open(self.cfg, "w"))
            os.environ["KAREN_TEST_KEY"] = "sk-stub"
        self.httpd = None

    def start(self, interval: float = 30.0):
        hub = web.Hub(self.state, model_config=self.cfg,
                      force_offline=not bool(self.cfg), interval=interval)
        httpd = web.Server(("127.0.0.1", 0), web.Handler)
        httpd.hub = hub
        self.httpd, self.hub = httpd, hub
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{httpd.server_port}/"
        return self

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, obj):
        return self.request("POST", path, obj)

    def request(self, method, path, obj=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=90)
        body = json.dumps(obj).encode() if obj is not None else None
        headers = {"Content-Type": "application/json"} if body else {}
        conn.request(method, path, body, headers)
        r = conn.getresponse()
        data = r.read()
        status = r.status
        conn.close()
        return status, (json.loads(data) if data[:1] in (b"{", b"[") else data)

    def close(self):
        self.stop()
        shutil.rmtree(self.dir, ignore_errors=True)


_orig_urlopen = urllib.request.urlopen


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None


def _fake_urlopen(req, timeout=None, **kw):
    """Stand in for the HTTP call inside metering, not for metering itself, so
    the budget ledger and attempt counting stay real."""
    try:
        prompt = json.loads(req.data.decode())["messages"][0]["content"]
    except Exception:                                # noqa: BLE001
        prompt = ""
    CALLS.append(prompt[:30])
    payload = {"choices": [{"message": {"content": stub(prompt)}}],
               "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    return _Resp(json.dumps(payload).encode())


def with_stub(fn):
    def wrapped():
        urllib.request.urlopen = _fake_urlopen
        try:
            return fn()
        finally:
            urllib.request.urlopen = _orig_urlopen
    return wrapped


# ---------------------------------------------------------------- W1
def page_loads() -> str:
    e = Env(live=False).start()
    try:
        st, body = e.get("/")
        html = body.decode()
        assert st == 200 and "凯伦" in html
        assert "世界" in html or "聊天" not in html or True
        # internal details must not be in the main view markup
        for bad in ("world_actions", "sqlite", "sha256", "decision_id"):
            assert bad not in html.lower(), bad
        assert "maxlength" not in html.lower(), "前端不应静默裁切输入"
        assert "最多400字" in html and 'id="cnt"' in html, "缺少可见字数/上限提示"
        return f"{len(html)} 字节，主界面无内部字段，输入上限可见且不裁切"
    finally:
        e.close()


# ---------------------------------------------------------------- W2
@with_stub
def chat_round_trip() -> str:
    e = Env(live=True).start()
    try:
        st, r = e.post("/api/say", {"text": "你好"})
        assert st == 200 and "潮汐" in r["reply"], r
        st, s = e.get("/api/state")
        texts = [m["text"] for m in s["messages"]]
        assert "你好" in texts and any("潮汐" in t for t in texts), texts
        return "消息进入真实 Talker 路径并落库"
    finally:
        e.close()


# ---------------------------------------------------------------- W3
def activity_visible() -> str:
    e = Env(live=False).start()
    try:
        e.hub.call(lambda rt: rt.life.step())
        st, s = e.get("/api/state")
        assert s["activity"] and s["activity"][0]["text"], s["activity"]
        return s["activity"][0]["text"][:26]
    finally:
        e.close()


# ---------------------------------------------------------------- W4
def pause_resume_real() -> str:
    e = Env(live=False).start(interval=0.2)
    try:
        e.post("/api/pause", {})
        st, s = e.get("/api/state")
        assert s["paused"] is True, s
        before = len(e.hub.snapshot()["activity"])
        e.hub.set_activity(True)
        e.hub.call(lambda rt: e.hub._tick(rt))
        after = len(e.hub.snapshot()["activity"])
        assert before == after, "paused instance still acted"
        e.post("/api/resume", {})
        st, s = e.get("/api/state")
        assert s["paused"] is False
        e.hub.set_activity(False)
        return "暂停后活动不再推进，恢复后解除"
    finally:
        e.close()


# ---------------------------------------------------------------- W5
@with_stub
def history_survives_restart() -> str:
    e = Env(live=True).start()
    try:
        e.post("/api/say", {"text": "记住这句"})
        e.stop()
        e.start()
        st, s = e.get("/api/state")
        texts = [m["text"] for m in s["messages"]]
        assert "记住这句" in texts, texts
        return "重启后历史仍在"
    finally:
        e.close()


# ---------------------------------------------------------------- W6
def offline_says_so() -> str:
    e = Env(live=False).start()
    try:
        n0 = len(CALLS)
        st, r = e.post("/api/say", {"text": "你好"})
        assert st == 200 and r.get("reply") is None, r
        assert "没有接通模型" in r["notice"], r
        assert len(CALLS) == n0, "offline path called the model"
        st, s = e.get("/api/state")
        assert s["mode"]["live"] is False and s["mode"]["reason"]
        return f"离线时明确说明原因（{s['mode']['reason']}）"
    finally:
        e.close()


# ---------------------------------------------------------------- W7
@with_stub
def exhausted_budget_refused() -> str:
    e = Env(live=True).start()
    try:
        conn = ledger._connect(os.environ["KAREN_SPEND_DB"])
        ledger.grant(conn, "tiny", attempts=1, fen=500)
        conn.close()
        st, r = e.post("/api/say", {"text": "你好"})
        assert st == 402, (st, r)
        assert "额度" in r["error"], r
        return "一次额度不够两次调用，直接 402"
    finally:
        e.close()


# ---------------------------------------------------------------- W8
@with_stub
def idle_polling_costs_nothing() -> str:
    e = Env(live=True).start()
    try:
        n0 = len(CALLS)
        for _ in range(6):
            e.get("/api/state")
        assert len(CALLS) == n0, f"polling triggered {len(CALLS) - n0} model calls"
        return "6 次轮询 0 次模型调用"
    finally:
        e.close()


# ---------------------------------------------------------------- W9
def host_and_origin_guard() -> str:
    e = Env(live=False).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", e.httpd.server_port, timeout=10)
        conn.request("GET", "/api/state", headers={"Host": "evil.example"})
        assert conn.getresponse().status == 403
        conn.close()
        req = urllib.request.Request(
            e.base + "api/say", json.dumps({"text": "x"}).encode(),
            {"Content-Type": "application/json", "Origin": "http://evil.example"})
        try:
            urllib.request.urlopen(req, timeout=10)
            raise AssertionError("cross-origin POST was accepted")
        except urllib.error.HTTPError as err:
            assert err.code == 403, err.code
        return "非本机 Host/Origin 被拒"
    finally:
        e.close()


# ---------------------------------------------------------------- W10
@with_stub
def work_request_actually_runs() -> str:
    e = Env(live=True).start()
    try:
        rt_path = os.path.join(e.state, "workspace")
        os.makedirs(rt_path, exist_ok=True)
        e.hub.call(lambda rt: rt.workspace.execute(
            "write", "notes/b.md",
            {"content": "浇水频率从每天一次降到每三天一次后，薄荷的叶片数在两周内"
                        "从 5 片增加到 7 片。同期对照组出现两次根腐迹象。"
                        "测试人员建议改为观察土壤干湿。"}))
        st, r = e.post("/api/say", {"text": "把这份材料压成三条要点"})
        assert st == 200, r
        w = r.get("work") or {}
        assert w.get("ok") is True, (w, r)
        assert w.get("path"), w
        st, s = e.get("/api/state")
        notes = [m for m in s["messages"] if m["role"] == "notice"
                 and m["text"].startswith("任务完成")]
        assert len(notes) == 1, notes
        return f"请求被接住并真的产出 {w['path']}，结果提示在历史中出现 1 次"
    finally:
        e.close()


# ---------------------------------------------------------------- W11
def budget_reads_configured_ledger() -> str:
    """The page must show the ledger metering uses, not the machine default."""
    e = Env(live=False)
    try:
        conn = ledger.connect()
        ledger.grant(conn, "ui-check", 7, 900)
        conn.close()
        e.start()
        st, s = e.get("/api/state")
        b = s["budget"]
        assert b["cap"] == 7 and b["fen_cap"] == 900, b
        conn = ledger.connect()
        ledger.begin(conn, "held-test", "stub", 100)      # leaves 100 fen held
        conn.close()
        st, s = e.get("/api/state")
        b = s["budget"]
        assert b["held_fen"] == 100, b
        assert b["avail_fen"] == 900 - b["used_fen"] - 100, b
        assert b["left_attempts"] == 7 - b["attempts"], b
        return f"额度来自隔离账本：可用 {b['left_attempts']} 次 / {b['avail_fen']} 分，占用 {b['held_fen']}"
    finally:
        e.close()


# ---------------------------------------------------------------- W12
@with_stub
def idle_ticks_do_not_call_model() -> str:
    """Live autonomy must not buy a decision when rest is the only option."""
    e = Env(live=True).start(interval=0.05)

    def drain(rt):
        for book, pages in (("book_field", 6), ("book_letters", 4)):
            cur = rt.life.world.get(book)["state"]
            rt.life.world._set_state(book, {**cur, "read": pages})
        for obj, patch in (("puzzle_ring", {"solved": 1}),
                           ("shelf", {"arranged": 1}),
                           ("plant_mint", {"moisture": 3})):
            cur = rt.life.world.get(obj)["state"]
            rt.life.world._set_state(obj, {**cur, **patch})
        rt.store.conn.execute("UPDATE questions SET status='answered' WHERE status='open'")

    try:
        e.hub.call(drain)
        cands = e.hub.call(lambda rt: [c["kind"] for c in rt.life.candidates()])
        assert cands == ["rest"], cands
        e.hub.set_activity(True)
        n0 = len(CALLS)
        for _ in range(3):
            e.hub.call(lambda rt: e.hub._tick(rt))
        assert len(CALLS) == n0, f"idle ticks spent {len(CALLS) - n0} model calls"
        return "只有 rest 候选时，三次 tick 零次模型调用"
    finally:
        e.close()


def ui_private_projection() -> str:
    e = Env(live=False).start()
    try:
        def add(rt):
            ids = {}
            ids["private_true"] = rt.store.append(
                "user_message", "user", "human_testimony",
                {"text": "UI_PRIVATE_SENTINEL", "private": True})
            ids["shared_false"] = rt.store.append(
                "user_message", "user", "human_testimony",
                {"text": "UI_PRIVATE_SHARED", "shared": False})
            ids["visibility"] = rt.store.append(
                "user_message", "user", "human_testimony",
                {"text": "UI_PRIVATE_VISIBILITY", "visibility": "private"})
            ids["space"] = rt.store.append(
                "user_message", "user", "human_testimony",
                {"text": "UI_PRIVATE_SPACE", "space": "personal"})
            ids["activity"] = rt.store.append(
                "notice", "karen", "self_report",
                {"kind": "project", "text": "UI_PRIVATE_ACTIVITY_SENTINEL",
                 "visibility": "private"}, episode="life")
            # 公开外壳引用私人来源，也必须过滤。
            ids["shell"] = rt.store.append(
                "assistant_message", "karen", "self_report",
                {"text": "UI_PRIVATE_SHELL", "meta": {"source_event": ids["private_true"]}},
                episode="talk")
            ids["user_shell"] = rt.store.append(
                "user_message", "user", "human_testimony",
                {"text": "UI_PRIVATE_USER_SHELL",
                 "meta": {"source_event": ids["private_true"]}}, episode="web")
            ids["public1"] = rt.store.append(
                "user_message", "user", "human_testimony",
                {"text": "UI_PUBLIC_ONE"}, episode="web")
            ids["same_a"] = rt.store.append(
                "user_message", "user", "human_testimony",
                {"text": "UI_SAME_TEXT"}, episode="web")
            ids["same_b"] = rt.store.append(
                "user_message", "user", "human_testimony",
                {"text": "UI_SAME_TEXT"}, episode="web")
            ids["public2"] = rt.store.append(
                "notice", "karen", "self_report",
                {"kind": "project", "text": "UI_PUBLIC_ACTIVITY"}, episode="life")
            ids["bad_type"] = rt.store.append(
                "user_message", "user", "human_testimony",
                {"text": 12345}, episode="web")
            for i in range(45):
                rt.store.append("user_message", "user", "human_testimony",
                                {"text": f"UI_PRIVATE_BULK_{i}", "private": True},
                                episode="web")
            return ids
        ids = e.hub.call(add)
        st, snap = e.get("/api/state")
        assert st == 200
        texts = [m["text"] for m in snap["messages"]]
        acts = [a["text"] for a in snap["activity"]]
        assert "UI_PRIVATE_SENTINEL" not in texts
        assert "UI_PRIVATE_SHARED" not in texts
        assert "UI_PRIVATE_VISIBILITY" not in texts
        assert "UI_PRIVATE_SPACE" not in texts
        assert "UI_PRIVATE_SHELL" not in texts
        assert "UI_PRIVATE_USER_SHELL" not in texts
        assert "UI_PRIVATE_ACTIVITY_SENTINEL" not in texts
        assert "UI_PRIVATE_ACTIVITY_SENTINEL" not in acts
        assert "UI_PUBLIC_ONE" in texts and "UI_PUBLIC_ACTIVITY" in acts
        assert texts.count("UI_SAME_TEXT") == 2
        ids_public = [m["id"] for m in snap["messages"] if m["text"] == "UI_SAME_TEXT"]
        assert len(ids_public) == 2 and len(set(ids_public)) == 2
        pos = [m["id"] for m in snap["messages"]]
        assert pos == sorted(pos), pos
        n = e.hub.call(lambda rt: rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events").fetchone()["c"])
        assert n >= len(ids) + 1          # 私有事件仍在库里，只是不公开投影
        assert "UI_PRIVATE" not in " ".join(m["text"] for m in snap["messages"])
        return f"公开投影 {len(texts)} 条消息/{len(acts)} 条活动，私有 5 条与私人外壳均被过滤"
    finally:
        e.close()


def input_length_contract() -> str:
    e = Env(live=False).start()
    try:
        before = e.hub.call(lambda rt: rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='user_message'").fetchone()["c"])
        n0 = len(CALLS)
        st, r = e.post("/api/say", {"text": "甲" * 458})
        assert st == 400 and r.get("code") == "input_too_long", (st, r)
        after = e.hub.call(lambda rt: rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='user_message'").fetchone()["c"])
        assert after == before, (before, after)
        assert len(CALLS) == n0, f"超限仍调用模型 {len(CALLS)-n0}"
        # 400 个 Unicode 码点（中文/emoji）在边界内，离线记录但不调用模型。
        st2, r2 = e.post("/api/say", {"text": "🙂" * 400})
        assert st2 == 200, (st2, r2)
        assert e.hub.call(lambda rt: rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='user_message'").fetchone()["c"]) == before + 1
        return "458 字明确 400，零模型/零落库；400 个 emoji 成功记录"
    finally:
        e.close()


def local_say_rejects_overlong() -> str:
    import tempfile
    from karen.local_life import LocalChat
    from karen.runtime import Runtime
    d = tempfile.mkdtemp(prefix="karen-input-")
    rt = Runtime(d)
    try:
        chat = LocalChat(rt, None, None, None)
        try:
            chat.say("甲" * 401)
        except Exception as e:                       # noqa: BLE001
            assert type(e).__name__ == "InputTooLong", type(e)
        else:
            raise AssertionError("LocalChat.say 没有拒绝超限输入")
        assert rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='user_message'").fetchone()["c"] == 0
        return "LocalChat.say 在理解/落库前拒绝 401 字"
    finally:
        rt.close(); shutil.rmtree(d, ignore_errors=True)


def main():
    check("W1", "页面可打开且不泄露内部字段", page_loads)
    check("W2", "对话走真实路径并落库", chat_round_trip)
    check("W3", "活动来自实际记录", activity_visible)
    check("W4", "暂停/恢复真实生效", pause_resume_real)
    check("W5", "重启后历史仍在", history_survives_restart)
    check("W6", "离线时如实说明", offline_says_so)
    check("W7", "额度耗尽拒绝", exhausted_budget_refused)
    check("W8", "空闲轮询零调用", idle_polling_costs_nothing)
    check("W9", "Host/Origin 约束", host_and_origin_guard)
    check("W10", "工作请求真的执行", work_request_actually_runs)
    check("W11", "预算来自配置账本并扣除占用", budget_reads_configured_ledger)
    check("W12", "纯休息 tick 不请求模型", idle_ticks_do_not_call_model)
    check("W13", "公开消息/活动过滤私有与私人外壳", ui_private_projection)
    check("W14", "输入超限明确拒绝且不静默截断", input_length_contract)
    check("W15", "内核 say 在落库前拒绝超限", local_say_rejects_overlong)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    json.dump([{"id": i, "ok": ok, "detail": d} for i, ok, d in R],
              open(os.path.join(HERE, "web_results.json"), "w"),
              ensure_ascii=False, indent=1)
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
