"""受限声明式流程执行器。

一个流程是一串步骤，每步只调用**已获准的工具**（workspace 读写/列目录）。
模型可以提议流程，但不能因为「是模型写的」就获得执行权：工具白名单在这里，
参数在这里校验，路径走 workspace 的沙箱。

持久化：每个流程的状态写到独立 JSON，支持暂停、恢复和明确失败。
"""
from __future__ import annotations

import json
import os
import time

TOOLS = {
    "workspace.write": ("path", "content"),
    "workspace.read": ("path",),
    "workspace.list": (),
    # 已登记的确定性算子：只读写 workspace，无 shell、无网络、参数受限。
    "text.index": ("out",),
    "text.dedupe": ("path", "out"),
}


class FlowError(RuntimeError):
    pass


def _check(step: dict) -> None:
    tool = step.get("tool")
    if tool not in TOOLS:
        raise FlowError(f"未获准的工具：{tool}")
    for arg in TOOLS[tool]:
        if arg not in (step.get("args") or {}):
            raise FlowError(f"{tool} 缺少参数 {arg}")


def _exec(rt, step: dict) -> dict:
    tool = step["tool"]
    args = step.get("args") or {}
    if tool == "workspace.write":
        r = rt.workspace.execute("write", args["path"], {"content": args["content"]})
        return {"path": args["path"], "bytes": len(args["content"])}
    if tool == "workspace.read":
        r = rt.workspace.execute("read", args["path"])
        return {"path": args["path"], "chars": len(r.get("text") or "")}
    if tool == "workspace.list":
        return {"entries": rt.workspace.execute("list", ".").get("entries", [])}
    if tool == "text.index":
        root = rt.workspace.root
        rows = []
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in sorted(files):
                if name.startswith("."):
                    continue
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root)
                try:
                    body = open(full, encoding="utf-8", errors="ignore").read()
                except OSError:
                    continue
                rows.append((rel, os.path.getsize(full), body.count("\n") + 1))
        lines = ["# 资料索引", "", "| 文件 | 字节 | 行数 |", "|---|---|---|"]
        lines += [f"| {p} | {b} | {n} |" for p, b, n in rows]
        rt.workspace.execute("write", args["out"], {"content": "\n".join(lines) + "\n"})
        return {"path": args["out"], "files": len(rows),
                "bytes": sum(b for _, b, _ in rows)}
    if tool == "text.dedupe":
        body = rt.workspace.execute("read", args["path"]).get("text") or ""
        mode = args.get("mode") or "normalized"
        seen, kept, total = set(), [], 0
        for line in body.splitlines():
            if not line.strip():
                continue
            total += 1
            key = line.strip() if mode == "exact" else " ".join(line.split()).lower()
            if key in seen:
                continue
            seen.add(key)
            kept.append(line.rstrip())
        rt.workspace.execute("write", args["out"], {"content": "\n".join(kept) + "\n"})
        return {"path": args["out"], "mode": mode, "before": total,
                "after": len(kept), "dropped": total - len(kept)}
    raise FlowError(tool)


class Flow:
    """一个流程实例，状态落在 state_path。"""

    def __init__(self, rt, flow: dict, state_path: str | None = None):
        self.rt = rt
        self.flow = flow
        self.id = flow.get("id") or f"flow-{int(time.time())}"
        self.state_path = state_path or os.path.join(
            rt.dir, "flows", f"{self.id}.json")
        self.state = self._load()

    def _load(self) -> dict:
        if os.path.exists(self.state_path):
            return json.load(open(self.state_path, encoding="utf-8"))
        return {"id": self.id, "done": [], "failed": [], "status": "pending",
                "log": [], "created_at": time.time()}

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        self.state["updated_at"] = time.time()
        json.dump(self.state, open(self.state_path, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)

    def steps(self) -> list[dict]:
        return self.flow.get("steps", [])

    def pending(self) -> int:
        return len([s for s in self.steps() if s.get("id") not in self.state["done"]])

    def run(self, max_steps: int | None = None) -> dict:
        """跑到完或第一次失败；max_steps 可只走一步就停，状态留给下次继续。"""
        ran = 0
        for step in self.steps():
            sid = step.get("id")
            if sid in self.state["done"]:
                continue
            if max_steps is not None and ran >= max_steps:
                self.state["status"] = "running"
                self.save()
                return {"ok": True, "partial": True, "done": list(self.state["done"]),
                        "pending": self.pending()}
            ran += 1
            try:
                _check(step)
                out = _exec(self.rt, step)
                self.state["done"].append(sid)
                self.state["log"].append({"step": sid, "ok": True, "out": out,
                                          "at": time.time()})
                self.rt.store.append("notice", "karen", "self_report",
                                     {"kind": "flow_step", "flow": self.id,
                                      "step": sid, "ok": True}, episode="life")
            except Exception as e:                       # noqa: BLE001
                self.state["failed"].append(sid)
                self.state["status"] = "failed"
                self.state["log"].append({"step": sid, "ok": False,
                                          "error": f"{type(e).__name__}: {e}",
                                          "at": time.time()})
                self.rt.store.append("notice", "karen", "self_report",
                                     {"kind": "flow_step", "flow": self.id,
                                      "step": sid, "ok": False,
                                      "error": f"{type(e).__name__}: {e}"},
                                     episode="life")
                self.save()
                return {"ok": False, "failed_at": sid, "error": str(e),
                        "done": list(self.state["done"])}
        self.state["status"] = "done"
        self.save()
        return {"ok": True, "done": list(self.state["done"])}
