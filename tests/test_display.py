#!/usr/bin/env python3
"""展示模式的离线自测：外发内容必须只有「这一句 + 合成房间状态」。

用打桩的 HTTP 层跑真实代码（metering、账本、SQLite、display.build 全是真的），
把实际会发出去的 payload 抓下来逐条检查。不联网、不花钱。
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import display, metering, spend as ledger      # noqa: E402
from karen.runtime import Runtime                          # noqa: E402
from karen.web import Hub                                  # noqa: E402

R = []
CALLS = []
SECRET_KEY = "sk-test-DO-NOT-LEAK-0123456789"

# 这些内容会被写进实例，但一条都不允许出现在外发文本里。
PRIVATE_CHAT = "我昨天在日记里写了：我的住址是某某路 7 号，别告诉别人。"
PRIVATE_FILE = "私人备忘：银行卡尾号 4321，门锁密码 889900。"
FILE_PATH = "~/私人/日记/2026-10-18.md"


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_urlopen(req, timeout=None):
    body = json.loads(req.data.decode())
    CALLS.append({"url": req.full_url, "headers": dict(req.headers), "body": body})
    payload = {"choices": [{"message": {"content": "你好，我是凯伦。"}}],
               "usage": {"prompt_tokens": 120, "completion_tokens": 9}}
    return FakeResp(json.dumps(payload).encode())


def install():
    import urllib.request
    urllib.request.urlopen = fake_urlopen


def fresh():
    d = tempfile.mkdtemp(prefix="karen-display-")
    os.environ["KAREN_SPEND_DB"] = os.path.join(d, "spend.db")
    conn = ledger.connect()
    ledger.grant(conn, "display-selftest", 20, 2000)
    conn.close()
    rt = Runtime(d, offline=False, network_allow={("127.0.0.1", 7863)})
    # 把不该外发的东西真的放进实例里
    rt.store.append("user_message", "user", "human_testimony", {"text": PRIVATE_CHAT})
    rt.store.append("assistant_message", "karen", "self_report",
                    {"text": "我记得，不会说出去。"})
    rt.workspace.execute("write", "notes/private.md", {"content": PRIVATE_FILE})
    return d, rt


def cfg(tmpdir: str | None = None) -> dict:
    """A real config file, written by the test: load_config validates it."""
    d = tmpdir or tempfile.mkdtemp(prefix="karen-cfg-")
    path = os.path.join(d, "model.json")
    body = {
        "base_url": "http://127.0.0.1:7863/v1",
        "model": "cn:deepseek-v4.1-flash",
        "api_key_env": "KAREN_MODEL_API_KEY",
        "thinking": "disabled",
        "pricing": {"in_cny_per_mtok": 20.0, "out_cny_per_mtok": 80.0,
                    "source": "selftest 上界"},
        "limits": {"enforce": True, "max_attempts": 20, "total_cny": 5.0,
                   "max_in_tokens": 4000, "max_out_tokens": 256},
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(body, f, ensure_ascii=False)
    return metering.load_config(path)


def cfg_path(tmpdir: str) -> str:
    p = os.path.join(tmpdir, "model.json")
    if not os.path.exists(p):
        cfg(tmpdir)
    return p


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


# ------------------------------------------------------------------ D1
def only_this_line_goes_out() -> str:
    d, rt = fresh()
    try:
        install()
        CALLS.clear()
        text = "我今天有点累。"
        r = display.reply(rt, cfg(), SECRET_KEY, text)
        assert r["text"], r
        assert len(CALLS) == 1, len(CALLS)
        sent = CALLS[0]["body"]["messages"][0]["content"]
        assert text in sent
        for bad in (PRIVATE_CHAT, PRIVATE_FILE, FILE_PATH, "银行卡", "门锁"):
            assert bad not in sent, f"外发了 {bad!r}"
        assert "karen.db" not in sent and ".local/share" not in sent
        # 房间摘要是允许的，但只能是合成对象的可观测字段
        assert "薄荷" in sent or "book_field" in sent or "plant_mint" in sent, sent[:200]
        assert SECRET_KEY not in sent
        return f"外发 {len(sent)} 字：只有用户这一句 + 房间状态"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ D2
def one_message_one_call() -> str:
    d, rt = fresh()
    try:
        install()
        CALLS.clear()
        display.reply(rt, cfg(), SECRET_KEY, "第一句")
        display.reply(rt, cfg(), SECRET_KEY, "第二句")
        assert len(CALLS) == 2, f"两句花了 {len(CALLS)} 次调用"
        assert CALLS[1]["body"]["messages"][0]["content"].count("第一句") == 0
        return "每条消息恰好一次调用；第二条不带第一条"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ D3
def hub_display_mode_guards() -> str:
    d, rt = fresh()
    rt.close()
    install()
    os.environ["KAREN_MODEL_API_KEY"] = SECRET_KEY
    CALLS.clear()
    h = Hub(d, model_config=cfg_path(d), display=True)
    try:
        assert h.live, "展示模式要求接通模型"
        r = h.set_activity(True)
        assert r.get("activity") is False and r.get("refused"), r
        h._tick(h.rt)
        h._tick(h.rt)
        assert len(CALLS) == 0, f"自主活动仍调用了 {len(CALLS)} 次"
        out = h.say("你好呀")
        assert out["reply"] == "你好，我是凯伦。", out
        assert len(CALLS) == 1, len(CALLS)
        snap = h.snapshot()
        assert snap["mode"]["display"] is True
        assert snap["mode"]["live"] is True
        return "自主活动被拒且零调用；发送一次恰好一次调用；模式标记为 display"
    finally:
        try:
            h.rt.close()
        except Exception:                        # noqa: BLE001
            pass
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ D4
def work_request_does_not_read_files() -> str:
    d, rt = fresh()
    try:
        install()
        CALLS.clear()
        text = "帮我总结 notes/private.md，三条要点"
        display.reply(rt, cfg(), SECRET_KEY, text)
        sent = CALLS[0]["body"]["messages"][0]["content"]
        assert "三条要点" in sent                      # 她的原话照发
        assert PRIVATE_FILE not in sent                 # 但没有去读文件
        assert "银行卡" not in sent
        return "工作式请求只当作一句话发送，没有读文件"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


def main():
    check("D1", "只外发当前句 + 合成房间状态", only_this_line_goes_out)
    check("D2", "一条消息一次调用", one_message_one_call)
    check("D3", "展示模式关闭自主活动", hub_display_mode_guards)
    check("D4", "工作式请求不读文件", work_request_does_not_read_files)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
