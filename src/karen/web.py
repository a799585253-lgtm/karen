"""A local page to actually use her, not a console.

One process, one writer. The Runtime lives on a single worker thread; HTTP
handlers either read the database through a read-only connection or hand a job
to that thread and wait. That keeps SQLite single-writer, keeps model calls off
the request threads, and makes it impossible for two chat POSTs to run the same
action twice.

Bound to loopback only. Host and Origin are checked, so a page on another origin
cannot drive her. Nothing here exposes the private space or the raw database.
"""
from __future__ import annotations

import re
import json
import os
import queue
import sqlite3
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import core, metering, spend as ledger, payload
from .runtime import Runtime

MAX_BODY = 32 * 1024
DEFAULT_INTERVAL = 45.0


def input_error(text: str) -> dict | None:
    """API/页面共用输入契约：超限明确拒绝，绝不截断后冒充完整输入。"""
    t = (text or "").strip()
    if not t:
        return {"error": "empty", "code": "empty"}
    if len(t) > payload.MAX_INPUT_CHARS:
        return {"error": f"输入 {len(t)} 字，超过 {payload.MAX_INPUT_CHARS} 字上限；"
                         "请拆分，或把长内容放进工作区文件后按文件任务提交。",
                "code": "input_too_long", "length": len(t),
                "limit": payload.MAX_INPUT_CHARS}
    return None


def uuid_slug(text: str, n: int = 6) -> str:
    """把项目标题变成安全的文件名片段。"""
    import re
    import uuid
    base = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "-", text).strip("-")[:24] or "project"
    return f"{base}-{uuid.uuid4().hex[:n]}"


def _ro(db_path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    return con


def artifact_bytes(hub, rel: str) -> tuple[bytes, str]:
    """已登记项目工件 + public_text 私密/符号链接/大小边界。"""
    rel = (rel or "").strip()
    registered = {p.get("artifact") for p in hub.projects.list() if p.get("artifact")}
    if rel not in registered or not rel.endswith((".html", ".md")):
        raise PermissionError("不是已登记的可公开项目工件")
    try:
        text = hub.rt.workspace.public_text(rel, max_bytes=512 * 1024)
    except Exception as e:                           # noqa: BLE001
        raise PermissionError(f"不可公开读取：{type(e).__name__}") from e
    ctype = ("text/html; charset=utf-8" if rel.endswith(".html")
             else "text/markdown; charset=utf-8")
    return text.encode("utf-8"), ctype


class Hub:
    """The only place that writes."""

    def __init__(self, state_dir: str, model_config: str | None = None,
                 force_offline: bool = False, interval: float = DEFAULT_INTERVAL,
                 display: bool = False, continuous: bool = False,
                 approved: bool | None = None, local: bool = False):
        self.state_dir = os.path.abspath(state_dir)
        self.db = os.path.join(self.state_dir, "karen.db")
        self.interval = interval
        self.display = bool(display)
        self.continuous = bool(continuous)
        self.local = bool(local)
        # 新增外传默认关闭：只有操作者显式设置环境变量才允许真正发送。
        self.approved = (os.environ.get("KAREN_CONTINUOUS_APPROVED") == "1"
                         if approved is None else bool(approved))
        self.q: queue.Queue = queue.Queue(maxsize=8)   # 有界：满了立即拒绝，不排队膨胀
        self.rt: Runtime | None = None
        self.cfg: dict | None = None
        self.key: str | None = None
        self.live = False
        self.offline_reason = "启动中"
        self.activity_on = bool(local)   # 本地模式默认只推进已排程项目，不调用云端
        self.last_tick = 0.0
        self._ready = threading.Event()
        self._resolve_mode(model_config, force_offline)
        self._thread = threading.Thread(target=self._run, daemon=True, name="karen-hub")
        self._thread.start()
        self._ready.wait(15)

    # ------------------------------------------------------------ mode
    def _resolve_mode(self, model_config: str | None, force_offline: bool) -> None:
        if force_offline:
            self.offline_reason = "以 --offline 启动"
            return
        path = model_config
        if not path:
            here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            cand = os.path.join(here, "config", "model.local.json")
            path = cand if os.path.exists(cand) else None
        if not path:
            self.offline_reason = "没有模型配置文件"
            return
        try:
            cfg = metering.load_config(path)
        except Exception as e:                      # noqa: BLE001
            self.offline_reason = f"模型配置不可用：{type(e).__name__}"
            return
        key = os.environ.get(cfg["api_key_env"])
        if not key:
            self.offline_reason = f"未设置 {cfg['api_key_env']}"
            return
        self.cfg, self.key, self.live = cfg, key, True
        self.model_config = path

    # ------------------------------------------------------------ worker
    def _run(self) -> None:
        try:
            allow = None
            if self.live:
                from urllib.parse import urlparse
                u = urlparse(self.cfg["base_url"])
                allow = {(u.hostname or "127.0.0.1", u.port or 80)}
            if self.local:
                allow = {("127.0.0.1", 8740)}
            self.rt = Runtime(self.state_dir, offline=not (self.live or self.local),
                              network_allow=allow, network_serve=True)
            if self.local:
                from . import localstack
                from . import project as projectmod
                from . import schedule as schedmod
                from . import wiki as wikimod
                from .local_life import LocalChat
                m = localstack.load_manifest()
                v = localstack.verify(m)
                if not v["ok"]:
                    self.offline_reason = "本地模型未就绪：" + "；".join(v["problems"])
                    self.local = False
                    self.live = False
                    return
                self.gen = localstack.LocalGen(m, port=8740)
                self.gen.start(timeout=180)
                self.laya = localstack.Laya(m)
                self.wiki = wikimod.Wiki(os.path.join(self.state_dir, "wiki"))
                self.sched = schedmod.Scheduler(self.rt)
                self.projects = projectmod.Projects(self.rt, self.wiki)
                self.local_chat = LocalChat(self.rt, self.gen, self.laya,
                                            self.wiki, self.projects, self.sched)
                self.live = True
                self.local_status = localstack.status(m)
                # 启动不自动开项目：只恢复已经到期的「继续」事项。
                # 新项目由用户点「提一个项目」触发，避免开机就烧模型。
                # 暂停或关掉自主活动时，这一步同样不许绕过。
                try:
                    due = [] if (self.rt.paused or not getattr(self, "activity_on", True)) else [
                        r for r in self.sched.due()
                        if json.loads(r["payload"]).get("action") == "continue"]
                    for r in due:
                        self._advance_project(json.loads(r["payload"]))
                        self.sched.mark(r["id"])
                    if not self.rt.paused and getattr(self, "activity_on", True):
                        try:
                            self._last_discovery = self._discover()
                        except Exception as e:            # noqa: BLE001
                            import traceback as _tb
                            self._last_discovery = {"error": f"{type(e).__name__}: {e}"}
                            try:
                                open(os.path.join(self.state_dir, "discovery-error.txt"), "a",
                                     encoding="utf-8").write(_tb.format_exc() + "\n")
                            except Exception:                 # noqa: BLE001
                                pass
                except Exception as e:                    # noqa: BLE001
                    try:
                        open(os.path.join(self.state_dir, "discovery-error.txt"), "a",
                             encoding="utf-8").write("outer:" + __import__("traceback").format_exc() + "\n")
                    except Exception:                     # noqa: BLE001
                        pass
                    pass
            if self.live and not self.local:
                from .talk import Talker
                self.talker = Talker(self.rt, self.cfg, self.key)
                if self.continuous:
                    from .continuous import Continuous
                    self.conv = Continuous(self.rt, self.cfg, self.key)
            else:
                self.talker = None
        except Exception:                            # noqa: BLE001
            self.offline_reason = "实例打开失败"
            traceback.print_exc()
        finally:
            self._ready.set()

        while True:
            try:
                fn, args, box, ev = self.q.get(timeout=self.interval)
            except queue.Empty:
                self._tick()
                continue
            if box.get("cancelled") or time.time() > box.get("deadline", 0):
                box["ok"] = {"busy": True, "notice": "任务在开始前已被取消（等待超时），没有执行"}
                ev.set()
                continue
            try:
                box["ok"] = fn(self.rt, *args)
            except Exception as e:                   # noqa: BLE001
                box["exc"] = e
            finally:
                ev.set()

    def call(self, fn, *args, timeout: float = 180.0):
        if self.rt is None:
            raise RuntimeError(self.offline_reason)
        box: dict = {"deadline": time.time() + 60}
        ev = threading.Event()
        try:
            self.q.put_nowait((fn, args, box, ev))
        except queue.Full:
            raise RuntimeError("她手上已经排满 8 条请求，这条没有开始，请稍后再发")
        if not ev.wait(timeout):
            box["cancelled"] = True
            raise TimeoutError("等待超时：未开始的任务已取消，不会在稍后偷偷执行；"
                               "已开始的任务会做完，结果不做自动重放")
        if "exc" in box:
            raise box["exc"]
        return box.get("ok")

    # ------------------------------------------------------------ local mode
    def _fingerprint(self) -> str:
        import hashlib
        scan = self.rt.workspace.public_walk(".", want_text=True, max_files=60,
                                             max_bytes=128 * 1024)
        items = []
        for f in scan["files"]:
            p = f["path"]
            if p.startswith(("notes/index-", "notes/dedupe-", "notes/search-")):
                continue
            txt = (f.get("text") or "")[:65536]      # 每份取前 64KiB；截断在记录里标明
            items.append([p, f["bytes"], hashlib.sha256(txt.encode()).hexdigest()[:16]])
        raw = json.dumps({"files": sorted(items), "truncated": scan.get("truncated", False)},
                         ensure_ascii=False)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def _discover(self) -> dict:
        """材料内容一变才重新提案；同版本不重复，反馈本身不重建索引。"""
        import json as _json
        path = os.path.join(self.state_dir, "discovery.json")
        try:
            seen = _json.load(open(path, encoding="utf-8"))
        except Exception:                            # noqa: BLE001
            seen = {}
        fp = self._fingerprint()
        if seen.get("fingerprint") == fp:
            return {"skipped": "unchanged", "fingerprint": fp}
        if self.projects.list(status="running"):
            return {"skipped": "running", "fingerprint": fp}

        cands = self.projects.propose()
        cands = [c for c in cands if not c.get("resume")][:1]
        done_titles = [p.get("title") or "" for p in self.projects.list(status="done")]
        if any("索引" in t for t in done_titles):
            cands = []          # 索引已做过，不因同一次材料变化重复立项
        for c in cands:
            c["plan"] = {"capability": "index", "args": {"root": "."},
                         "reason": "Wiki 未解决：先做可查索引"}
            c["title"] = "整理公开资料索引"
        scan = self.rt.workspace.public_walk(".", max_files=50, max_bytes=256 * 1024)
        material = [f for f in scan["files"]
                    if not (f["path"].startswith("notes/index-")
                            or f["path"].startswith("notes/dedupe-")
                            or f["path"].startswith("notes/search-"))]
        if material:
            cands.append({"title": "做一份离线可搜索的资料页", "why": "公开资料发生变化",
                          "origin": "self",
                          "plan": {"capability": "search_page", "args": {"root": "."},
                                   "reason": "把现有公开资料做成可检索小样"}})
        if not cands:
            _json.dump({"fingerprint": fp}, open(path, "w", encoding="utf-8"))
            return {"proposed": 0, "fingerprint": fp}
        pick = self.local_chat.choose(cands)
        if not pick["chosen"]:
            _json.dump({"fingerprint": fp, "waited": pick["reason"]},
                       open(path, "w", encoding="utf-8"))
            return {"waited": pick["reason"], "fingerprint": fp, "scores": pick["scores"]}
        cand = pick["chosen"]
        spec = cand["plan"]
        slug = uuid_slug(cand["title"])
        from . import planner as plannermod
        steps = plannermod.steps_for(spec["capability"], spec.get("args") or {}, slug)
        # 同一能力已有完成的版本 → 在同一项目上开 v2，而不是换 uuid 重建
        done = [p for p in self.projects.list(status="done")
                if (p.get("plan") or {}).get("capability") == spec["capability"]]
        if done:
            p = done[-1]
            self.projects.revise(p["id"], steps,
                                 reason=f"材料内容变化（fp {seen.get('fingerprint')}→{fp}）",
                                 sources_fp=fp)
            self.sched.add("project.advance", time.time() + 2,
                           {"action": "continue", "id": p["id"]})
            self.projects.advance(p["id"], max_steps=1)
            _json.dump({"fingerprint": fp, "revised": p["id"], "reason": pick["reason"]},
                       open(path, "w", encoding="utf-8"))
            return {"revised": p["id"], "version": p["version"], "reason": pick["reason"],
                    "fingerprint": fp, "scores": pick["scores"]}
        res = self._advance_project({"action": "propose", "title": cand["title"],
                                     "origin": cand.get("origin", "self"),
                                     "plan": spec})
        _json.dump({"fingerprint": fp, "created": res.get("created"),
                    "reason": pick["reason"]}, open(path, "w", encoding="utf-8"))
        return {"created": res.get("created"), "reason": pick["reason"],
                "fingerprint": fp, "scores": pick["scores"]}

    def _preview(self, artifact: str | None) -> str:
        """受限预览：只读 workspace 公开文件，最多 500 字。"""
        if not artifact:
            return ""
        try:
            return (self.rt.workspace.public_text(artifact, max_bytes=4000) or "")[:500]
        except Exception:                            # noqa: BLE001
            return ""
    def _local_bootstrap_safe(self) -> None:
        try:
            self._bootstrap_project()
            self.sched.run_due({"project.advance": self._advance_project})
        except Exception as e:                       # noqa: BLE001
            try:
                self.rt.store.append("notice", "karen", "self_report",
                                     {"kind": "bootstrap_error",
                                      "text": f"{type(e).__name__}: {e}"},
                                     episode="life")
            except Exception:                        # noqa: BLE001
                pass

    def _bootstrap_project(self) -> None:
        """没有项目且没有待办时才提议一次；完成后不自动补新的。"""
        if self.projects.list() or self.sched.pending():
            return
        self.sched.add("project.advance", time.time() + 3,
                       {"action": "propose"})

    def _project_receipt(self, plan: dict, text: str) -> dict:
        """接受后立刻按同一计划建/续项目；回执只写真实结果。"""
        sub = self._advance_project({"action": "propose", "title": text,
                                     "origin": "user_request", "plan": plan,
                                     "accepted": True})
        pid = sub.get("created")
        if not pid:
            why = (sub.get("verdict") or sub.get("negotiate") or sub.get("unsupported")
                   or sub.get("waited") or sub.get("skipped") or "未建立")
            return {"ok": False, "check": f"项目未建立：{why}"}
        p = self.projects.get(pid) or {}
        art = p.get("artifact")
        extra = ""
        if art and str(art).endswith(".html"):
            try:
                page = self.rt.workspace.public_text(art, max_bytes=400 * 1024)
                m = re.search(r"共 (\d+) 份", page)
                if m:
                    extra = f"；{m.group(1)} 份资料"
            except Exception:                        # noqa: BLE001
                extra = ""
        ok = p.get("status") == "done"
        return {"ok": ok,
                "check": (f"项目 {pid}「{p.get('title')}」{p.get('status')}，"
                          f"版本 v{p.get('version', 1)}，工件 {art}{extra}")}

    def _advance_project(self, payload: dict) -> dict:
        if getattr(getattr(self, "rt", None), "paused", False):
            return {"skipped": "已暂停，不推进项目"}
        if payload.get("action") == "propose":
            if self.projects.list(status="running"):
                return {"skipped": "已有进行中的项目"}
            title = (payload.get("title") or "").strip()
            origin_hint = payload.get("origin") or ("user_request" if title else "self")
            from . import planner as plannermod
            cands = self.projects.propose()
            pick = None
            if title:
                spec = payload.get("plan") or plannermod.understand(
                    title, payload.get("target"), self.rt.workspace)
                if spec.get("missing"):
                    return {"negotiate": spec["missing"]}
                if not spec.get("capability"):
                    return {"unsupported": spec.get("reason") or f"当前能力不支持「{title}」"}
                from . import will as willmod
                args0 = spec.get("args") or {}
                if origin_hint == "user_request" and not payload.get("accepted"):
                    d = willmod.decide(self.rt.store, self.rt.clock, request=title,
                                       target=args0.get("path") or args0.get("root"),
                                       cost_units=0)
                    if d["verdict"] != "accept":
                        return {"verdict": d["verdict"], "reason": d["reason"]}
                cand = {"title": title, "origin": origin_hint,
                        "why": "用户提出，内核已接受" if origin_hint == "user_request"
                        else "材料变化触发", "plan": spec}
            elif not cands:
                return {"proposed": 0}
            else:
                pick = self.local_chat.choose(cands)
                cand = pick["chosen"]
                if not cand:
                    return {"waited": pick["reason"], "scores": pick["scores"]}
                spec = cand.get("plan") or plannermod.understand(cand["title"], None,
                                                                 self.rt.workspace)
                if not spec.get("capability"):
                    return {"waited": f"候选没有可执行计划：{cand['title']}"}
            cap = spec["capability"]
            if cap not in ("index", "dedupe", "search_page"):
                return {"unsupported": spec.get("reason") or f"项目不支持 {cap}"}
            scan = self.rt.workspace.public_walk(".", want_text=False,
                                                 max_files=100, max_bytes=1024 * 1024)
            scan["files"] = [f for f in scan["files"]
                             if not (f["path"].startswith("notes/index-")
                                     or f["path"].startswith("notes/dedupe-")
                                     or f["path"].startswith("notes/search-"))]
            if not scan["files"]:
                return {"skipped": "没有可处理的公开材料"}
            slug = uuid_slug(cand["title"])
            args = dict(spec.get("args") or {})
            if cap == "dedupe" and not args.get("path"):
                big = max((f for f in scan["files"]
                           if f["path"].endswith((".md", ".txt"))),
                          key=lambda f: f["bytes"], default=None)
                if not big:
                    return {"negotiate": "去重需要一个具体的文本文件"}
                args["path"] = big["path"]
                spec = {**spec, "args": args}
            steps = plannermod.steps_for(cap, args, slug)
            index_path = steps[0]["args"].get("out")
            sources = []
            for f in scan["files"][:12]:
                try:
                    digest = self.rt.workspace.public_text(f["path"], max_bytes=64 * 1024)
                except Exception:                    # noqa: BLE001
                    digest = ""
                import hashlib
                sources.append({"path": f["path"], "bytes": f["bytes"],
                                "sha256": hashlib.sha256(digest.encode()).hexdigest()[:16]
                                if digest else None,
                                "version": f"sha16:{hashlib.sha256(digest.encode()).hexdigest()[:12]}"
                                if digest else "unreadable"})
            markers = {"index": ["资料索引", "| 文件"],
                       "dedupe": ["去重", "丢弃"],
                       "search": ["检索", "没有匹配"]}[cap if cap != "search_page" else "search"]
            p = self.projects.create(
                cand["title"], cand.get("why", ""), steps,
                origin=cand.get("origin", "self"), artifact=index_path,
                sources=sources, accept_markers=markers,
                plan=spec, sources_fp=self._fingerprint() if hasattr(self, "_fingerprint") else None)
            self.sched.add("project.advance", time.time() + 2,
                           {"action": "continue", "id": p["id"]})
            self.projects.advance(p["id"], max_steps=1)   # 立刻走第一步，回执可见
            return {"created": p["id"], "reason": "用户指定" if title else pick["reason"],
                    "signal": None if title else pick.get("signal"),
                    "scores": None if title else pick.get("scores"),
                    "capability": cap, "plan": spec}
        pid = payload.get("id")
        if not pid:
            return {"skipped": True}
        res = self.projects.advance(pid, max_steps=1)
        if res.get("partial"):
            self.sched.add("project.advance", time.time() + 2,
                           {"action": "continue", "id": pid})
        elif not res.get("ok") and (self.projects.get(pid) or {}).get("status") == "running":
            self.sched.add("project.advance", time.time() + 30,
                           {"action": "continue", "id": pid})
        return {"advanced": pid, "ok": res.get("ok"), "status": res.get("status"),
                "done": res.get("done"), "pending": res.get("pending"),
                "error": res.get("error")}

    # ------------------------------------------------------------ actions
    def say(self, text: str) -> dict:
        err = input_error(text)
        if err:
            return err
        text_ = (text or "").strip()
        def job(rt):
            if self.local:
                return self.local_chat.say(text_, on_accept=self._project_receipt)
            if not self.live:
                rt.store.append("user_message", "user", "human_testimony",
                                {"text": text_}, episode="web")
                notice = (f"现在没有接通模型（{self.offline_reason}），所以她不能自然回答。"
                          "记录、活动和历史仍然可用；启用方式见 README「接通模型」。")
                # Keep the explanation in the record too, so it is still there
                # after a refresh instead of vanishing with the page.
                rt.store.append("notice", "karen", "self_report",
                                {"kind": "offline", "text": notice}, episode="web")
                return {"reply": None, "notice": notice}
            if self.continuous:
                # 多轮模式：先记话，再看是否获准外发。未获准时只给预览。
                if not self.approved:
                    pv = self.conv.preview(text_)      # 先预览，历史里不含这一句
                    rt.store.append("user_message", "user", "human_testimony",
                                    {"text": text_}, episode="web")
                    notice = ("连续模式还没有获准外发：这句话没有发给模型。"
                              "下面是原本会发送的清单，可在「详情」里核对。")
                    rt.store.append("notice", "karen", "self_report",
                                    {"kind": "not_approved", "text": notice},
                                    episode="web")
                    return {"reply": None, "notice": notice, "preview": pv}
                return self.conv.say(text_)
            if self.display:
                # 展示模式：一次调用，只带这一句和合成房间状态。
                from .display import reply as display_reply
                d = display_reply(rt, self.cfg, self.key, text_)
                if d["text"]:
                    rt.store.append("assistant_message", "karen", "self_report",
                                    {"text": d["text"]}, episode="web")
                    return {"reply": d["text"], "display": True}
                notice = f"模型这次没有返回内容（{d.get('error') or d.get('status')}）。"
                rt.store.append("notice", "karen", "self_report",
                                {"kind": "model_empty", "text": notice}, episode="web")
                return {"reply": None, "notice": notice}
            r = self.talker.say(text_)
            out = {"reply": r["reply"], "intent": r.get("intent"),
                   "decision": r.get("decision")}
            # A work request that was accepted must actually run, or the
            # "accept" is just a sentence.
            if r.get("intent") == "work" and str(r.get("decision") or "").startswith("accept"):
                from .work import run as work_run
                w = work_run(rt, self.cfg, self.key, text_, r.get("target"))
                out["work"] = {"ok": w.get("ok"), "path": w.get("path"),
                               "check": w.get("check"), "explain": w.get("explain")}
                # Persisted with text so the result shows once, in history,
                # and survives a refresh like any other message.
                result_text = (f"任务完成：{w.get('path') or ''}（{w.get('check') or ''}）"
                               if w.get("ok") else
                               f"任务未完成：{w.get('explain') or w.get('check') or '没有产出'}")
                rt.store.append("notice", "karen", "self_report",
                                {"kind": "work_result", "ok": bool(w.get("ok")),
                                 "path": w.get("path"), "check": w.get("check"),
                                 "text": result_text},
                                episode="web")
            elif r.get("intent") == "work":
                out["work"] = {"ok": None, "explain": r.get("reply")}
            return out
        return self.call(job, timeout=240)

    def preview(self, text: str) -> dict:
        """离线预览：算出会外发什么，不调用模型、不写事件。"""
        def job(rt):
            if not self.continuous:
                return {"error": "当前不是连续模式"}
            if not self.live:
                return {"error": f"没有接通模型：{self.offline_reason}"}
            return self.conv.preview(text)
        return self.call(job)

    def _tick(self, rt=None) -> None:
        """Low-frequency autonomy. One step per interval, and it rests."""
        rt = rt or self.rt
        if self.local and rt is not None:
            # 全局暂停 / 关掉自主活动时，排程一步都不许跑（队列保留）。
            if rt.paused or not self.activity_on:
                return
            try:
                self._last_discovery = self._discover()   # 材料/反馈变化才提案
            except Exception as e:                        # noqa: BLE001
                self._last_discovery = {"error": f"{type(e).__name__}: {e}"}
            try:
                self.sched.run_due({"project.advance": self._advance_project})
            except Exception:                        # noqa: BLE001
                pass
            return
        if not self.activity_on or rt is None or rt.paused or self.display:
            return
        try:
            if self.live:
                from .mind import open_mind
                mind = open_mind(rt, self.model_config)
                rt.life.step(mind=mind)
            else:
                rt.life.step()
        except Exception as e:                       # noqa: BLE001
            rt.store.append("notice", "karen", "self_report",
                            {"kind": "activity_error", "error": str(e)[:200]},
                            episode="life")

    def set_paused(self, paused: bool) -> dict:
        def job(rt):
            if paused:
                rt.pause()
            else:
                rt.resume()
            return {"paused": paused}
        return self.call(job)

    def set_activity(self, on: bool) -> dict:
        if self.display:
            # 展示模式只做单轮对话，不跑自主活动：那会自己发起付费调用。
            return {"activity": False, "refused": "展示模式下自主活动关闭"}
        self.activity_on = bool(on)
        return {"activity": self.activity_on}

    def _public_message_rows(self, con, limit: int = 40) -> list[dict]:
        """公开消息投影：统一私有判定，分页向前补足，异常 payload 跳过。"""
        out: list[dict] = []
        seen: set[int] = set()
        before = None
        while len(out) < limit:
            q = ("SELECT id, occurred_at, kind, payload FROM events"
                 " WHERE kind IN ('user_message','assistant_message','notice')")
            args: list = []
            if before is not None:
                q += " AND id<?"
                args.append(before)
            q += " ORDER BY id DESC LIMIT 80"
            rows = list(con.execute(q, args))
            if not rows:
                break
            for r in rows:
                eid = int(r["id"])
                if eid in seen:
                    continue
                seen.add(eid)
                try:
                    p = json.loads(r["payload"])
                except Exception:                    # noqa: BLE001
                    continue
                if not isinstance(p, dict) or payload.event_private(con, p):
                    continue
                text = p.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                role = ("user" if r["kind"] == "user_message" else
                        "karen" if r["kind"] == "assistant_message" else "notice")
                out.append({"id": eid, "at": r["occurred_at"], "role": role,
                            "text": text})
                if len(out) >= limit:
                    break
            before = int(rows[-1]["id"])
            if len(rows) < 80:
                break
        return out

    def _public_activity_rows(self, con, limit: int = 8) -> list[dict]:
        """活动投影同样复用 event_private；私人 notice 不进入公开活动。"""
        out: list[dict] = []
        seen: set[int] = set()
        before = None
        while len(out) < limit:
            q = ("SELECT id, occurred_at, payload FROM events"
                 " WHERE ((kind='observation' AND producer='world')"
                 "    OR (kind='notice' AND json_extract(payload,'$.kind') IN"
                 "        ('project','project_done','project_failed','choose')))")
            args: list = []
            if before is not None:
                q += " AND id<?"
                args.append(before)
            q += " ORDER BY id DESC LIMIT 80"
            rows = list(con.execute(q, args))
            if not rows:
                break
            for r in rows:
                eid = int(r["id"])
                if eid in seen:
                    continue
                seen.add(eid)
                try:
                    p = json.loads(r["payload"])
                except Exception:                    # noqa: BLE001
                    continue
                if not isinstance(p, dict) or payload.event_private(con, p):
                    continue
                text = p.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                out.append({"at": r["occurred_at"], "text": text})
                if len(out) >= limit:
                    break
            before = int(rows[-1]["id"])
            if len(rows) < 80:
                break
        return out

    # ------------------------------------------------------------ reads
    def snapshot(self) -> dict:
        paused = stopped = False
        activity: list[dict] = []
        messages: list[dict] = []
        counts = {}
        if os.path.exists(self.db):
            con = _ro(self.db)
            try:
                meta = {r["key"]: r["value"] for r in con.execute("SELECT key,value FROM meta")}
                paused = meta.get("paused") == "1"
                stopped = meta.get("stopped") == "1"
                activity = self._public_activity_rows(con, 8)
                messages = self._public_message_rows(con, 40)
                counts = {
                    "interests": con.execute("SELECT COUNT(*) c FROM interests").fetchone()["c"],
                    "questions": con.execute(
                        "SELECT COUNT(*) c FROM questions WHERE status='open'").fetchone()["c"],
                    "boundaries": con.execute(
                        "SELECT COUNT(*) c FROM boundaries WHERE status='active'").fetchone()["c"],
                }
            finally:
                con.close()
        b = {"attempts": 0, "cap": 0, "left_attempts": 0, "used_fen": 0,
             "held_fen": 0, "unknown_fen": 0, "fen_cap": 0, "avail_fen": 0}
        try:
            conn = ledger.connect()          # honours KAREN_SPEND_DB
            s = ledger.summary(conn)
            conn.close()
            b = {"attempts": s["attempts"], "cap": s["cap"],
                 "left_attempts": s["left_attempts"], "used_fen": s["used_fen"],
                 "held_fen": s["held_fen"], "unknown_fen": s["unknown_fen"],
                 "fen_cap": s["fen_cap"], "avail_fen": s["avail_fen"]}
        except Exception:                            # noqa: BLE001
            pass
        interests = []
        digest = ""
        try:
            from . import resident as residentmod
            snap = residentmod.snapshot_db(self.db, self.projects)
            digest = residentmod.digest_text(snap) if snap else ""
        except Exception:                            # noqa: BLE001
            digest = ""
        try:
            import sqlite3
            cc = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
            cc.row_factory = sqlite3.Row
            if cc.execute("SELECT 1 FROM sqlite_master WHERE name='interests'").fetchone():
                interests = [dict(r) for r in cc.execute(
                    "SELECT object_id, state, weight, note FROM interests"
                    " WHERE state IN ('trial','maintained') ORDER BY weight DESC LIMIT 4")]
            cc.close()
        except Exception:                            # noqa: BLE001
            interests = []
        projects = []
        pdir = os.path.join(self.state_dir, "projects")
        if os.path.isdir(pdir):
            rows = []
            for f in os.listdir(pdir):
                if not f.endswith(".json"):
                    continue
                try:
                    p = json.load(open(os.path.join(pdir, f), encoding="utf-8"))
                except Exception:            # noqa: BLE001
                    continue
                rows.append(p)
            rows.sort(key=lambda p: p.get("created_at") or 0)
            for p in rows[-4:]:
                projects.append({"id": p.get("id"), "title": p.get("title"),
                                 "status": p.get("status"), "stage": p.get("stage"),
                                 "origin": p.get("origin"),
                                 "created_at": p.get("created_at"),
                                 "artifact": p.get("artifact"),
                                 "artifact_preview": self._preview(p.get("artifact"))})
        return {"mode": {"live": self.live, "model": (self.cfg or {}).get("model"),
                         "display": self.display, "continuous": self.continuous,
                         "local": self.local,
                         "approved": self.approved,
                         "reason": None if self.live else self.offline_reason},
                "local_status": getattr(self, "local_status", None),
                "paused": paused, "stopped": stopped,
                "activity_on": self.activity_on, "interval": self.interval,
                "budget": b, "activity": activity,
                "interests": interests, "projects": projects,
                "state_digest": digest, "discovery": getattr(self, "_last_discovery", None),
                "messages": list(reversed(messages)), "counts": counts}


PAGE = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>凯伦</title><style>
:root{--bg:#f6f5f2;--card:#fff;--ink:#1b1b1a;--muted:#6b6a66;--line:#e2e0da;
--accent:#3f6f5a;--warn:#a4552d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.6 -apple-system,"Noto Sans SC","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{display:grid;grid-template-columns:1fr 320px;gap:18px;max-width:1080px;
margin:0 auto;padding:18px;height:100vh}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;
display:flex;flex-direction:column;overflow:hidden}
header{padding:12px 18px;border-bottom:1px solid var(--line);display:flex;
align-items:center;gap:10px;justify-content:space-between}
h1{font-size:16px;margin:0;font-weight:600}
.badge{font-size:12px;padding:3px 9px;border-radius:999px;background:#eee9df;color:var(--muted)}
.badge.live{background:#e3f0e9;color:var(--accent)}
.badge.off{background:#f6e6dd;color:var(--warn)}
#log{flex:1;overflow-y:auto;padding:18px;display:flex;flex-direction:column;gap:10px}
.msg{max-width:78%;padding:9px 13px;border-radius:12px;white-space:pre-wrap;word-break:break-word}
.me{align-self:flex-end;background:var(--accent);color:#fff}
.her{align-self:flex-start;background:#f0eee8}
.note{align-self:flex-start;background:#fbf3e6;color:#7a5a2e;font-size:13px;
border:1px dashed #e3cda6}
form{display:flex;gap:8px;padding:12px 18px;border-top:1px solid var(--line)}
input{flex:1;border:1px solid var(--line);border-radius:10px;padding:10px 12px;font:inherit}
button{border:1px solid var(--line);background:#fff;border-radius:10px;padding:9px 14px;
font:inherit;cursor:pointer}
button.primary{background:var(--accent);color:#fff;border-color:var(--accent)}
button:disabled{opacity:.5;cursor:default}
aside{display:flex;flex-direction:column;gap:14px;min-height:0}
.box{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px}
.box h2{font-size:13px;margin:0 0 10px;color:var(--muted);font-weight:600;letter-spacing:.04em}
.kv{display:flex;justify-content:space-between;font-size:13px;padding:3px 0}
.kv b{font-weight:600}
#acts{list-style:none;margin:0;padding:0;font-size:13px;color:var(--muted);
max-height:260px;overflow-y:auto}
#acts li{padding:6px 0;border-bottom:1px solid #f1efe9}
#acts li:last-child{border:0}
.row{display:flex;gap:8px}
.row button{flex:1}
details summary{cursor:pointer;color:var(--muted);font-size:12px}
</style></head><body><div class="wrap">
<section class="panel">
  <header><h1>凯伦</h1><span id="mode" class="badge">连接中…</span></header>
  <div id="log"></div>
  <div id="hint" style="display:none;padding:8px 18px 0;font-size:12px;color:#7a5a2e;
    background:#fbf3e6;border-top:1px solid #e3cda6;line-height:1.5"></div>
  <form id="f"><input id="t" placeholder="和她说点什么…（最多400字）" autocomplete="off">
  <span id="cnt" style="font-size:11px;color:#8a8579;white-space:nowrap">0/400</span>
  <button class="primary" id="send">发送</button>
  <button type="button" id="mkproj" title="用工作区公开资料建索引">整理资料</button></form>
  <details id="pvbox" style="display:none;padding:0 18px 12px">
    <summary style="cursor:pointer;color:var(--muted);font-size:12px">这会发送什么（预览，不调用模型）</summary>
    <pre id="pv" style="white-space:pre-wrap;font-size:12px;background:#f6f5f2;border:1px solid var(--line);
      border-radius:8px;padding:10px;max-height:240px;overflow:auto;margin:8px 0 0"></pre>
  </details>
</section>
<aside>
  <div class="box"><h2>她在经营什么</h2>
    <div id="intr" style="font-size:13px;color:var(--muted);margin-bottom:6px">—</div>
    <details style="margin-bottom:6px"><summary style="font-size:11.5px;color:#8a8579">内部状态（技术）</summary>
    <div id="dig" style="font-size:11.5px;color:#8a8579;white-space:pre-wrap;margin:4px 0 6px">—</div></details>
    <ul id="proj" style="list-style:none;margin:0 0 6px;padding:0;font-size:13px"></ul>
    <h2 style="font-size:12px;color:var(--muted);margin:10px 0 2px">最近动作</h2>
    <ul id="acts"><li>—</li></ul></div>
  <div class="box"><h2>状态</h2>
    <div class="kv"><span>自主活动</span><b id="act">—</b></div>
    <div class="kv"><span>暂停</span><b id="paused">—</b></div>
    <div class="kv"><span>额度</span><b id="budget">—</b></div>
    <div class="row" style="margin-top:10px">
      <button id="p">暂停</button><button id="r">恢复</button>
    </div>
    <div class="row" style="margin-top:8px">
      <button id="a">开启自主活动</button>
    </div>
  </div>
  <div class="box"><details><summary>详情</summary>
    <div class="kv"><span>兴趣</span><b id="c1">—</b></div>
    <div class="kv"><span>未答疑问</span><b id="c2">—</b></div>
    <div class="kv"><span>生效边界</span><b id="c3">—</b></div>
  </details></div>
</aside></div>
<script>
const $=s=>document.querySelector(s), log=$('#log');
function bubble(cls,text){const d=document.createElement('div');d.className='msg '+cls;
 d.textContent=text;log.appendChild(d);log.scrollTop=log.scrollHeight}
function note(t){bubble('note',t)}
async function j(url,opt){const r=await fetch(url,opt);
 if(!r.ok){const raw=await r.text();let msg=raw;try{const e=JSON.parse(raw);msg=e.error||raw}catch(_){}
   throw new Error(msg)}return r.json()}
let seen=new Set();
const mk=$('#mkproj');
if(mk){mk.onclick=async()=>{mk.disabled=true;
  try{await j('/api/project',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({title:'整理工作区资料'})});await refresh();}
  catch(e){note('项目未建成：'+e.message)}finally{mk.disabled=false}};}
async function refresh(){
  try{
    const s=await j('/api/state');
    const m=$('#mode');
    if(s.mode.live&&s.mode.local){
      m.textContent='本地模式 · Qwen2.5-7B + Laya';
      m.className='badge live';
      $('#hint').style.display='block';
      $('#hint').textContent='本地推理：不消耗云端额度，不上传对话。Laya 只提供判断信号，'+
        '接不接活、怎么改状态由内核决定。';
      $('#a').disabled=true;$('#a').textContent='自主活动（本地模式）';
    }else if(s.mode.live&&s.mode.continuous){
      m.textContent='连续模式 · '+(s.mode.model||'')+(s.mode.approved?'':' · 未授权外发');
      m.className='badge '+(s.mode.approved?'live':'off');
      $('#hint').style.display='block';
      $('#hint').textContent=s.mode.approved
        ?'连续模式会发送：你这一句、最近几条对话、最近真实活动。不读文件、不读账本、不发私人条目。'
        :'连续模式还没获准外发：发送只会生成本地预览，不会调用模型。核对后由你授权再开启。';
      $('#pvbox').style.display='block';
      $('#a').disabled=true;$('#a').textContent='自主活动（连续模式暂关）';
    }else if(s.mode.live&&s.mode.display){
      m.textContent='展示模式 · '+(s.mode.model||'');
      m.className='badge live';
      $('#hint').style.display='block';
      $('#hint').textContent='点击发送只会把你这一句和房间状态（书、薄荷等合成对象）交给 DeepSeek；'+
        '不会自动发送历史、不读文件、不跑自主活动。本轮工作功能未启用。';
      $('#a').disabled=true;$('#a').textContent='自主活动（展示模式关闭）';
    }else{
      m.textContent=s.mode.live?('已接通 '+(s.mode.model||'')):('离线 · '+(s.mode.reason||''));
      m.className='badge '+(s.mode.live?'live':'off');
    }
    $('#act').textContent=s.activity_on?('开 · 每 '+Math.round(s.interval)+' 秒一次'):'关';
    $('#paused').textContent=s.paused?'是':'否';
    const b=s.budget;
    $('#budget').textContent = (b.cap > 0)
      ? ('本地活动可用 · 云端已授权（已用 '+b.attempts+'/'+b.cap+' 次）')
      : '本地活动可用 · 云端未授权（0 次额度）';
    $('#c1').textContent=s.counts.interests??'—';
    $('#c2').textContent=s.counts.questions??'—';
    $('#c3').textContent=s.counts.boundaries??'—';
    const stName={trial:'试行中',maintained:'保持中',suspended:'暂停',done:'完成',
      running:'进行中',blocked:'受阻',queued:'待开始'};
    const originName={seed:'演示初始偏好',user:'你提出',self:'自己发起',user_request:'你提出'};
    const ul=$('#acts');ul.innerHTML='';
    (s.activity.length?s.activity:[{text:'还没有活动记录'}]).forEach(a=>{
      const li=document.createElement('li');li.textContent=a.text;ul.appendChild(li)});
    const it=$('#intr');
    if(it){it.textContent=(s.interests&&s.interests.length)
      ? s.interests.map(i=>{const src=(i.note||'').startsWith('[seed]')?' · 演示初始偏好'
          :((i.note||'').startsWith('[user]')?' · 你提出':'');
          return (i.object_id||'')+'（'+(stName[i.state]||i.state)+'）'+src;}).join(' · ')
      : '还没有维持中的兴趣';}
    const dg=$('#dig');
    if(dg){dg.textContent=s.state_digest||'（还没有内部状态记录）';}
    const pj=$('#proj');
    if(pj){const openSet=window.__openArt||(window.__openArt=new Set());
      pj.querySelectorAll('details[data-art]').forEach(d=>{
        if(d.open)openSet.add(d.dataset.art);else openSet.delete(d.dataset.art);});
      pj.innerHTML='';
      const rows=(s.projects||[]).slice().reverse();
      (rows.length?rows:[{title:'还没有项目',status:'—',stage:''}]).forEach(p=>{
        const li=document.createElement('li');
        li.textContent=p.title+' · '+(stName[p.status]||p.status)+
          (p.origin?(' · '+(originName[p.origin]||'')):'');
        li.style.padding='3px 0';li.style.borderBottom='1px solid #f1efe9';
        if(p.artifact){
          const d=document.createElement('details');d.style.margin='2px 0 6px';
          d.dataset.art=p.artifact;
          if(window.__openArt&&window.__openArt.has(p.artifact))d.open=true;
          d.addEventListener('toggle',()=>{const s=window.__openArt||(window.__openArt=new Set());
            if(d.open)s.add(p.artifact);else s.delete(p.artifact);});
          const s=document.createElement('summary');s.textContent='工件 '+p.artifact;
          s.style.fontSize='12px';d.appendChild(s);
          const pre=document.createElement('pre');
          pre.textContent=p.artifact_preview||'（预览不可用）';
          pre.style.whiteSpace='pre-wrap';pre.style.fontSize='11.5px';
          pre.style.maxHeight='120px';pre.style.overflow='auto';
          const bar=document.createElement('div');
          const mk=(label,dl)=>{const a=document.createElement('a');
            a.href='/artifact?path='+encodeURIComponent(p.artifact)+(dl?'&download=1':'');
            a.textContent=label;a.style.fontSize='12px';a.style.marginRight='10px';
            if(!dl){a.target='_blank';a.rel='noopener';}
            return a;};
          bar.appendChild(mk('打开工件',false));
          bar.appendChild(mk('下载',true));
          d.appendChild(bar);d.appendChild(pre);li.appendChild(d);}
        pj.appendChild(li);});}
    // History is the only source of bubbles; each event id renders once.
    (s.messages||[]).forEach(x=>{
      if(seen.has(x.id))return;seen.add(x.id);
      bubble(x.role==='user'?'me':(x.role==='karen'?'her':'note'),x.text)});
  }catch(e){}
}
function showPreview(p){
  if(!p||!p.understand)return;
  const b=(p.understand.blocks||[]).map(x=>x.class+' '+x.chars+'字').join('、');
  const r=p.reply||{};
  $('#pv').textContent='理解请求：'+p.understand.chars+' 字（'+b+'）\n回复请求：约 '
    + (r.chars_estimate||'?') +' 字（决定与核对要等第一轮，含 '
    + ((r.unknown||[]).join('/')) + '）\n\n--- 会发送的内容 ---\n'
    + (p.understand_prompt||'');
  $('#pvbox').open=true;
}
$('#f').addEventListener('submit',async ev=>{
  ev.preventDefault();const el=$('#t');const text=el.value.trim();if(!text)return;
  if(Array.from(text).length>400){note('最多400字：请拆分，或把长内容放进工作区文件后再提交。');el.focus();return;}
  $('#send').disabled=true;
  try{
    const r=await j('/api/say',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text})});
    if(r.error){note(r.error);return;}
    if(r.preview)showPreview(r.preview);
    if(r.fault)note(r.notice||'没有发出去');
    el.value='';$('#cnt').textContent='0/400';
    await refresh();                 // the stored event draws the bubble, once
  }catch(e){note('未发送：'+e.message);el.focus()}
  finally{$('#send').disabled=false}
});
$('#t').addEventListener('input',()=>{
  $('#cnt').textContent=Array.from($('#t').value.trim()).length+'/400';
});
$('#t').addEventListener('input',async()=>{
  if($('#pvbox').style.display==='none')return;
  const text=$('#t').value.trim();if(!text)return;
  try{const p=await j('/api/preview',{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({text})});
    if(!p.error)showPreview(p);}catch(e){}
});
$('#p').onclick=async()=>{await j('/api/pause',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});refresh()};
$('#r').onclick=async()=>{await j('/api/resume',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});refresh()};
$('#a').onclick=async(e)=>{const s=await j('/api/state');
  const on=!s.activity_on;
  await j('/api/activity',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({on})});
  e.target.textContent=on?'关闭自主活动':'开启自主活动';refresh()};
refresh();setInterval(refresh,3000);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "karen-local"

    def log_message(self, fmt, *args):              # quieter than default
        return

    # -------------------------------------------------------- guards
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip()
        port = self.server.server_port
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        port = self.server.server_port
        return origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _guard(self) -> bool:
        if not self._host_ok():
            self._json({"error": "bad host"}, 403)
            return False
        return True

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("body too large")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    # -------------------------------------------------------- routes
    def artifact(self, rel: str) -> tuple[bytes, str]:
        """只返回已登记项目工件；走 public_text 的私密/符号链接/大小边界。"""
        hub = self.server.hub
        rel = (rel or "").strip()
        registered = {p.get("artifact") for p in hub.projects.list() if p.get("artifact")}
        if rel not in registered:
            raise PermissionError("不是已登记的项目工件")
        if not rel.startswith("notes/") or not rel.endswith((".html", ".md")):
            raise PermissionError("不支持的工件类型")
        try:
            text = hub.rt.workspace.public_text(rel, max_bytes=512 * 1024)
        except Exception as e:                       # noqa: BLE001
            raise PermissionError(f"不可公开读取：{type(e).__name__}") from e
        ctype = ("text/html; charset=utf-8" if rel.endswith(".html")
                 else "text/markdown; charset=utf-8")
        return text.encode("utf-8"), ctype

    def _artifact(self) -> None:
        """只服务本项目生成的 notes/{index,dedupe,search}-* 工件，隔离执行。"""
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(self.path).query)
        rel = (q.get("path") or [""])[0]
        dl = (q.get("download") or [""])[0] == "1"
        hub = self.server.hub
        try:
            data, ctype = artifact_bytes(hub, rel)
        except PermissionError as e:
            return self._json({"error": str(e)}, 403)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        # 隔离：工件脚本不能联网、不能读同源 cookie/DOM，只允许自身内联样式与脚本
        self.send_header("Content-Security-Policy",
                         "sandbox allow-scripts; default-src 'none'; "
                         "script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "img-src 'none'; connect-src 'none'; form-action 'none'; base-uri 'none'")
        disp = "attachment" if dl else "inline"
        from urllib.parse import quote
        fname = os.path.basename(rel)
        ascii_name = fname.encode("ascii", "ignore").decode() or "artifact.html"
        self.send_header(
            "Content-Disposition",
            f"{disp}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(fname)}")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._guard():
            return
        path = self.path.split("?")[0]
        if path == "/":
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/api/state":
            try:
                self._json(self.server.hub.snapshot())
            except Exception as e:                   # noqa: BLE001
                self._json({"error": str(e)}, 500)
            return
        if path == "/artifact":
            return self._artifact()
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._guard() or not self._origin_ok():
            if self._host_ok():
                self._json({"error": "bad origin"}, 403)
            return
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
        if ctype != "application/json":
            self._json({"error": "expect application/json"}, 415)
            return
        try:
            body = self._body()
        except Exception as e:                       # noqa: BLE001
            self._json({"error": f"bad body: {e}"}, 400)
            return
        hub = self.server.hub
        path = self.path.split("?")[0]
        try:
            if path == "/api/say":
                text = str(body.get("text") or "")
                err = input_error(text)
                if err:
                    self._json(err, 400)
                    return
                self._json(hub.say(text))
            elif path == "/api/pause":
                self._json(hub.set_paused(True))
            elif path == "/api/resume":
                self._json(hub.set_paused(False))
            elif path == "/api/activity":
                self._json(hub.set_activity(bool(body.get("on"))))
            elif path == "/api/project":
                if not hub.local:
                    self._json({"error": "只在本地模式可用"}, 400)
                    return
                payload = {"action": "propose"}
                title = str(body.get("title") or "").strip()
                if title:
                    payload["title"] = title[:60]      # 用户明确指定：不经过 Laya 的自我提案
                self._json(hub.call(lambda rt: hub._advance_project(payload), timeout=300))
            elif path == "/api/preview":
                text = str(body.get("text") or "")
                err = input_error(text)
                if err:
                    self._json(err, 400)
                    return
                self._json(hub.preview(text))
            else:
                self._json({"error": "not found"}, 404)
        except core.BudgetExhausted as e:
            self._json({"error": "额度已用完", "detail": str(e)}, 402)
        except Exception as e:                       # noqa: BLE001
            self._json({"error": str(e)}, 500)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # 允许在 TIME_WAIT 之后重绑；仍在监听同一端口的进程不会被抢（那需要 SO_REUSEPORT）。
    allow_reuse_address = True


def find_port(preferred: int = 8765, host: str = "127.0.0.1", tries: int = 20) -> int:
    import socket
    for p in range(preferred, preferred + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, p))
                return p
            except OSError:
                continue
    raise RuntimeError("没有可用端口")


def serve(state_dir: str, *, port: int = 0, open_browser: bool = True,
          model_config: str | None = None, force_offline: bool = False,
          interval: float = DEFAULT_INTERVAL, display: bool = False,
          continuous: bool = False, local: bool = False) -> None:
    hub = Hub(state_dir, model_config=model_config, force_offline=force_offline,
              interval=interval, display=display, continuous=continuous, local=local)
    p = port or find_port()
    httpd = Server(("127.0.0.1", p), Handler)
    httpd.hub = hub                            # type: ignore[attr-defined]
    url = f"http://127.0.0.1:{p}/"
    print(f"凯伦已在本机启动：{url}")
    print(f"实例：{hub.state_dir}")
    print(f"模型：{'已接通 ' + (hub.cfg or {}).get('model', '') if hub.live else '离线（' + hub.offline_reason + '）'}")
    if display:
        print("模式：展示模式（单轮；只发送当前这句 + 合成房间状态；自主活动关闭）")
    if continuous:
        print("模式：连续模式（多轮 + 意愿 + 工作；"
              + ("已授权外发" if hub.approved else "未授权外发，只做本地预览") + "）")
    if local:
        print("模式：本地模式（本地 7B + Laya；不消耗云端额度）")
    print("只监听 127.0.0.1；按 Ctrl-C 停止。")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:                        # noqa: BLE001
            print("（没能自动打开浏览器，请手动访问上面的地址）")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default=os.environ.get(
        "KAREN_HOME", os.path.expanduser("~/.local/share/karen/instance")))
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--model-config", default=None)
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    ap.add_argument("--display", action="store_true",
                    help="展示模式：单轮，只发送当前输入 + 合成房间状态")
    ap.add_argument("--continuous", action="store_true",
                    help="连续模式：多轮对话 + 意愿 + 工作（默认不授权外发）")
    ap.add_argument("--local", action="store_true",
                    help="本地模式：本地 7B + Laya，不消耗云端额度")
    a = ap.parse_args(argv)
    serve(a.state, port=a.port, open_browser=not a.no_browser,
          model_config=a.model_config, force_offline=a.offline,
          interval=a.interval, display=a.display, continuous=a.continuous,
          local=a.local)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
