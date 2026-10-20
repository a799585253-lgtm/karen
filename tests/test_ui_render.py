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
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from html import unescape
from html.parser import HTMLParser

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


class RegionText(HTMLParser):
    """只收集指定 id 元素的可见文本，避免把侧栏同一事实算成聊天重复。"""
    _VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
             "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, target: str):
        super().__init__()
        self.target = target
        self.active = False
        self.depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if not self.active and dict(attrs).get("id") == self.target:
            self.active = True
            self.depth = 1
            return
        if self.active and tag not in self._VOID:
            self.depth += 1

    def handle_startendtag(self, tag, attrs):
        if not self.active and dict(attrs).get("id") == self.target:
            self.active = False

    def handle_endtag(self, tag):
        if self.active:
            self.depth -= 1
            if self.depth <= 0:
                self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def region_text(dom: str, target: str) -> str:
    p = RegionText(target)
    p.feed(dom)
    return p.text()


def dom_text(dom: str, target_id: str) -> str:
    m = re.search(r'<[^>]*id="' + re.escape(target_id) + r'"[^>]*>(.*?)</',
                  dom, re.S)
    return unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""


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
        # 只数聊天区域；最近动作侧栏可以合法展示同一条 notice 事实。
        chat = region_text(dom, "log")
        n_unique = chat.count(UNIQUE)
        n_repeat = chat.count(REPEAT)
        n_notice = chat.count("现在没有接通模型（测试环境）")
        total_notice = dom.count("现在没有接通模型（测试环境）")
        assert n_unique == 1, f"{UNIQUE} 在聊天气泡出现 {n_unique} 次（应为 1）"
        assert n_repeat == 2, f"{REPEAT} 在聊天气泡出现 {n_repeat} 次（应为 2）"
        assert n_notice == 1, f"离线说明在聊天气泡出现 {n_notice} 次（应为 1；DOM 总计 {total_notice}，含合法最近动作）"
        return (f"聊天气泡：唯一消息 {n_unique} 次、重复输入 {n_repeat} 次、"
                f"离线说明 {n_notice} 次；DOM 总计 notice={total_notice}")
    finally:
        e.close()


def page_shows_configured_budget() -> str:
    e = Env()
    try:
        dom = dump_dom(e.url, budget_ms=6000)
        # 隔离账本本身是真实的 9 次 / 700 分；页面只展示次数与授权状态。
        snap = e.hub.snapshot()
        b = snap["budget"]
        assert b["attempts"] == 0 and b["cap"] == 9 and b["left_attempts"] == 9, b
        assert b["fen_cap"] == 700 and b["avail_fen"] == 700, b
        budget_text = dom_text(dom, "budget")
        assert "本地活动可用" in budget_text, "额度区没有区分本地活动"
        assert "云端已授权" in budget_text, "额度区没有标出云端授权状态"
        assert "已用 0/9 次" in budget_text, "额度区没有显示隔离账本的 0/9 次数"
        assert "463" not in dom and "30 次" not in dom, "页面读到了正式账本"
        return (f"DOM=「{budget_text}」；"
                f"隔离账本 attempts={b['attempts']}/{b['cap']}，fen={b['avail_fen']}/{b['fen_cap']}")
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
