"""持续生活的最小闭环：提出项目 → 选择 → 做出工件 → 记录失败与后续 → 重启继续。

项目不是预写的读书/浇花清单：提案来自她自己记下的缺口（Wiki 里的 open question）、
未完成的项目和已获准的环境能力。种子示例会标 `origin="seed"`，界面必须显示这个标记。

没有可做的项目时返回 `None`，调用方进入等待；**不制造活动、不靠心跳保活**。
"""
from __future__ import annotations

import json
import os
import time
import uuid

from . import flows


class Projects:
    def __init__(self, rt, wiki):
        self.rt = rt
        self.wiki = wiki
        self.root = os.path.join(rt.dir, "projects")
        os.makedirs(self.root, exist_ok=True)

    # ------------------------------------------------------------ storage
    def _path(self, pid: str) -> str:
        return os.path.join(self.root, f"{pid}.json")

    def save(self, p: dict) -> None:
        p["updated_at"] = time.time()
        json.dump(p, open(self._path(p["id"]), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)

    def get(self, pid: str) -> dict | None:
        f = self._path(pid)
        return json.load(open(f, encoding="utf-8")) if os.path.exists(f) else None

    def list(self, status: str | None = None) -> list[dict]:
        out = []
        for f in sorted(os.listdir(self.root)):
            if f.endswith(".json"):
                p = json.load(open(os.path.join(self.root, f), encoding="utf-8"))
                if status is None or p.get("status") == status:
                    out.append(p)
        return out

    # ------------------------------------------------------------ propose
    def propose(self) -> list[dict]:
        """候选来自真实缺口：未完成项目、Wiki 里的疑问、环境里可做的工件。"""
        cands = []
        for p in self.list(status="running"):
            cands.append({"title": f"继续：{p['title']}", "why": "上次没做完",
                          "origin": p.get("origin", "self"), "resume": p["id"]})
        gaps = [n for n in self.wiki.all() if n["meta"].get("tags", "").find("open") >= 0]
        for g in gaps[:3]:
            cands.append({"title": f"回答：{g['meta'].get('title', g['slug'])}",
                          "why": "Wiki 里标记为未解决的问题",
                          "origin": "self", "from_wiki": g["slug"]})
        if not cands:
            return []          # 没有真实缺口就等待，不注入"观察笔记"来制造忙碌
        return cands[:4]

    # ------------------------------------------------------------ create
    def create(self, title: str, why: str, steps: list[dict], *,
               origin: str = "self", artifact: str | None = None,
               accept_markers: list[str] | None = None,
               sources: list[dict] | None = None,
               plan: dict | None = None, sources_fp: str | None = None) -> dict:
        pid = f"prj-{uuid.uuid4().hex[:8]}"
        p = {"id": pid, "title": title, "why": why, "origin": origin,
             "status": "running", "stage": "idea", "created_at": time.time(),
             "steps": steps, "artifact": artifact, "failures": [],
             "sources": sources or [], "result": None,
             "plan": plan or {}, "version": 1, "sources_fp": sources_fp,
             "accept_markers": accept_markers or ["依据", "结论", "下一步"],
             "next_steps": [], "history": []}
        # 流程状态独立存，便于暂停/恢复
        flow = flows.Flow(self.rt, {"id": f"{pid}-flow", "steps": steps},
                          os.path.join(self.rt.dir, "flows", f"{pid}.json"))
        p["flow_path"] = flow.state_path
        self.save(p)
        self.rt.store.append("notice", "karen", "self_report",
                             {"kind": "project", "project": pid, "title": title,
                              "origin": origin, "text": f"开始一个项目：{title}"},
                             episode="life")
        return p

    # ------------------------------------------------------------ advance
    def revise(self, pid: str, steps: list[dict], *, reason: str,
               sources_fp: str, sources: list[dict] | None = None) -> dict:
        """材料/反馈变化后在同一个项目上开新版本；不换 uuid，不复用旧流程状态。"""
        p = self.get(pid)
        if not p:
            raise KeyError(pid)
        ver = int(p.get("version") or 1) + 1
        old_artifact = p.get("artifact")
        p["version"] = ver
        p["status"] = "running"
        p["stage"] = "prototype"
        p["steps"] = steps
        p["failures"] = p.get("failures") or []
        p["result"] = None
        p["next_steps"] = []
        p["sources_fp"] = sources_fp
        if sources:
            p["sources"] = sources
        p.setdefault("history", []).append(
            {"at": time.time(), "event": "revise", "version": ver,
             "reason": reason, "previous_artifact": old_artifact})
        p["flow_path"] = os.path.join(self.rt.dir, "flows", f"{pid}-v{ver}.json")
        p["artifact"] = steps[-1]["args"].get("out")
        self.save(p)
        self.rt.store.append("notice", f"project:{pid}", "self_report",
                             {"kind": "project_revised", "title": p["title"],
                              "version": ver, "reason": reason})
        return p

    def advance(self, pid: str, max_steps: int | None = None) -> dict:
        p = self.get(pid)
        if not p:
            raise KeyError(pid)
        if p["status"] != "running":
            return {"ok": False, "error": f"项目状态是 {p['status']}"}
        flow = flows.Flow(self.rt, {"id": f"{pid}-flow", "steps": p["steps"]},
                          p["flow_path"])
        res = flow.run(max_steps=max_steps)
        p["history"].append({"at": time.time(), **res})
        if res.get("partial"):
            p["stage"] = "prototype"
            p["result"] = {"receipts": flow.state.get("log", [])[-5:], "partial": True}
            self.save(p)
            return {"ok": True, "partial": True, "status": "running",
                    "done": res["done"], "pending": res.get("pending")}
        if res["ok"]:
            art = p.get("artifact")
            art_path = os.path.join(self.rt.workspace.root, art) if art else ""
            body = ""
            if art and os.path.exists(art_path):
                body = open(art_path, encoding="utf-8").read().strip()
            lines = [l for l in body.splitlines() if l.strip()]
            # 验收：工件必须真的回答了这个缺口，而不是一段空泛笔记。
            markers = p.get("accept_markers") or ["依据", "结论", "下一步"]
            ok_art = len(body) >= 60 and len(lines) >= 3 and (
                p["why"][:8] in body
                or sum(w in body for w in markers) >= 2)
            if not ok_art:
                p["status"] = "blocked"
                p["failures"].append({"step": "artifact_check", "at": time.time(),
                                      "error": f"工件过于单薄（{len(body)} 字/{len(lines)} 行）"})
                p["next_steps"] = ["补上依据与结论，重新生成工件"]
                self.rt.store.append("notice", "karen", "self_report",
                                     {"kind": "project_failed", "project": pid,
                                      "text": f"项目未通过自检：{p['title']}（工件单薄）"},
                                     episode="life")
                self.save(p)
                return {"ok": False, "status": p["status"], "result": res,
                        "artifact_ok": False}
            p["status"] = "done"
            p["artifact_ok"] = True
            p["stage"] = "verified"
            p["result"] = {"receipts": flow.state.get("log", [])[-6:],
                           "artifact_bytes": len(body), "steps": len(p["steps"])}
            if art and os.path.exists(os.path.join(self.rt.workspace.root, art)):
                n = self.wiki.write(f"project-{pid}", p["title"],
                                    f"项目产出：`{art}`\n\n起因：{p['why']}",
                                    source=f"project/{pid}", version="1",
                                    confidence="fact", visibility="shared",
                                    tags="project artifact")
                p["wiki"] = n
            cap = (p.get("plan") or {}).get("capability") or "general"
            ver = int(p.get("version") or 1)
            if p.get("learned_version") != ver:
                try:
                    self.wiki.write(
                        f"method-{cap}", f"方法：{cap}（来自项目 v{ver}）",
                        (f"适用条件：workspace 公开材料上做 {cap}。\n"
                         f"步骤：{' → '.join(s.get('tool', '') for s in p['steps'])}\n"
                         f"来源：项目 {pid} v{ver}；工件 `{art}`\n"
                         "限制：只调用已登记算子；不执行任意代码、不读私人目录。"),
                        source=f"project/{pid}", version=str(ver), confidence="fact",
                        visibility="shared", tags=f"method {cap}")
                    now = time.time()
                    with self.rt.store.tx() as c:
                        c.execute(
                            "INSERT INTO evaluations(object_id,dim,value,uncertainty,version,updated_at)"
                            " VALUES(?,?,?,?,?,?) ON CONFLICT(object_id,dim) DO UPDATE SET"
                            " value=excluded.value, uncertainty=excluded.uncertainty,"
                            " version=excluded.version, updated_at=excluded.updated_at",
                            (f"capability:{cap}", "competence",
                             min(1.0, 0.55 + 0.05 * ver), 0.2, f"proj-v{ver}", now))
                        row = c.execute(
                            "SELECT valence,arousal,control,uncertainty,relation FROM affect"
                            " ORDER BY at DESC LIMIT 1").fetchone()
                        b = dict(row) if row else {"valence": 0.0, "arousal": 0.05,
                                                   "control": 0.55, "uncertainty": 0.3,
                                                   "relation": 0.55}
                        c.execute(
                            "INSERT INTO affect(at,valence,arousal,control,uncertainty,relation,basis)"
                            " VALUES(?,?,?,?,?,?,?)",
                            (now, min(1.0, b["valence"] + 0.05), b["arousal"],
                             min(1.0, b["control"] + 0.03), max(0.0, b["uncertainty"] - 0.02),
                             b["relation"],
                             json.dumps({"source": "project_done", "project": pid,
                                         "capability": cap, "version": ver},
                                        ensure_ascii=False)))
                    p["learned_version"] = ver
                except Exception as e:               # noqa: BLE001
                    p.setdefault("failures", []).append(
                        {"step": "learn", "error": f"{type(e).__name__}: {e}",
                         "at": time.time()})
        else:
            p["failures"].append({"step": res.get("failed_at"),
                                  "error": res.get("error"), "at": time.time()})
            p["next_steps"] = [f"修复失败步骤：{res.get('failed_at')}"]
            if len(p["failures"]) >= 3:
                p["status"] = "blocked"
            self.rt.store.append("notice", "karen", "self_report",
                                 {"kind": "project_failed", "project": pid,
                                  "step": res.get("failed_at"),
                                  "error": res.get("error"),
                                  "text": f"项目受阻：{res.get('error')}"},
                                 episode="life")
        self.save(p)
        return {"ok": res["ok"], "status": p["status"], "result": res}

    def wait_or_none(self) -> dict | None:
        """没有可推进的项目就返回 None——调用方等待事件，不制造活动。"""
        running = [p for p in self.list(status="running") if p.get("steps")]
        return {"running": len(running), "next": running[0]["id"] if running else None} \
            if running else None
