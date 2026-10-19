#!/usr/bin/env python3
"""Browser-level check of the page: each stored message renders exactly once.

The API tests cannot see the duplication bug, because it lives in the renderer:
the old page drew a bubble on submit, then re-appended the whole history on the
next poll. This test drives a real headless browser, lets the 3-second poll run
several times, and counts occurrences in the resulting DOM.

No model, no network: the server is local and offline.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import spend as ledger, web            # noqa: E402
from karen.runtime import Runtime                 # noqa: E402

R = []
BROWSERS = ["chromium", "google-chrome-stable", "google-chrome", "chromium-browser"]
UNIQUE = "界面核对甲"
REPEAT = "重复句"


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


def browser_bin() -> str:
    for b in BROWSERS:
        if shutil.which(b):
            return shutil.which(b)
    raise AssertionError("没有可用的无头浏览器")


def dump_dom(url: str, budget_ms: int = 9000) -> str:
    b = browser_bin()
    profile = os.path.join("/tmp", f"karen-dom-{os.getpid()}")
    cmd = [b, "--headless=new", "--disable-gpu", "--no-sandbox",
           "--disable-dev-shm-usage", f"--user-data-dir={profile}",
           f"--virtual-time-budget={budget_ms}", "--dump-dom", url]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    shutil.rmtree(profile, ignore_errors=True)
    dom = out.stdout
    if "<html" not in dom.lower():
        raise AssertionError(f"浏览器没返回 DOM：{(out.stderr or '')[-200:]}")
    return dom


class Env:
    def __init__(self):
        self.dir = os.path.join("/tmp", f"karen-ui-{os.getpid()}")
        shutil.rmtree(self.dir, ignore_errors=True)
        os.makedirs(self.dir, exist_ok=True)
        os.environ["KAREN_SPEND_DB"] = os.path.join(self.dir, "spend.db")
        conn = ledger.connect()
        ledger.grant(conn, "ui-render", 9, 700)
        conn.close()
        rt = Runtime(self.dir, offline=True)
        rt.store.append("user_message", "user", "human_testimony",
                        {"text": UNIQUE}, episode="web")
        rt.store.append("notice", "karen", "self_report",
                        {"kind": "offline", "text": "现在没有接通模型（测试环境）"},
                        episode="web")
        for _ in range(2):
            rt.store.append("user_message", "user", "human_testimony",
                            {"text": REPEAT}, episode="web")
        rt.close()
        self.hub = web.Hub(self.dir, force_offline=True, interval=30)
        self.httpd = web.Server(("127.0.0.1", 0), web.Handler)
        self.httpd.hub = self.hub
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)


def page_renders_each_message_once() -> str:
    e = Env()
    try:
        dom = dump_dom(e.url)
        # The poll runs every 3s; with a 9s budget the page refreshed several
        # times. A renderer that re-appends history would show 3 copies here.
        n_unique = dom.count(UNIQUE)
        n_repeat = dom.count(REPEAT)
        assert n_unique == 1, f"{UNIQUE} 出现 {n_unique} 次"
        assert n_repeat == 2, f"{REPEAT} 出现 {n_repeat} 次（两次相同输入应为两次）"
        assert dom.count("现在没有接通模型（测试环境）") == 1
        return f"轮询多轮后：唯一消息 1 次、重复输入 2 次、离线说明 1 次"
    finally:
        e.close()


def page_shows_configured_budget() -> str:
    e = Env()
    try:
        dom = dump_dom(e.url, budget_ms=6000)
        assert "可用 9 次" in dom, "页面没有显示隔离账本的次数"
        assert "700 分" in dom, "页面没有显示隔离账本的金额"
        assert "463" not in dom and "30 次" not in dom, "页面读到了正式账本"
        return "页面显示 9 次 / 700 分，未读正式账本"
    finally:
        e.close()


def main():
    check("B1", "浏览器渲染：每条消息只出现一次", page_renders_each_message_once)
    check("B2", "浏览器渲染：额度来自隔离账本", page_shows_configured_budget)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    json.dump([{"id": i, "ok": ok, "detail": d} for i, ok, d in R],
              open(os.path.join(HERE, "ui_render_results.json"), "w"),
              ensure_ascii=False, indent=1)
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
