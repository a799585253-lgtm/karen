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
    "text.search_page": ("root", "out"),
}

SEARCH_HTML = """<!doctype html><meta charset="utf-8">
<title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:820px;margin:2rem auto;padding:0 1rem}}
input{{width:100%;padding:.6rem;font-size:1rem;border:1px solid #ccc;border-radius:6px}}
.hit{{border-bottom:1px solid #eee;padding:.6rem 0}} .p{{color:#666;font-size:.85rem}}
mark{{background:#ffe9a8}} #q{{color:#888;font-size:.9rem}}</style>
<h2>{title}</h2>
<p id="q">共 {n} 份公开资料；输入关键词过滤（完全离线，无网络请求）。</p>
<input id="s" placeholder="输入关键词…" autocomplete="off">
<div id="out"></div>
<script id="docs" type="application/json">{data}</script>
<script>
const docs = JSON.parse(document.getElementById('docs').textContent);
const out = document.getElementById('out');
function esc(s){{return s.replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));}}
function render(q){{
  out.innerHTML = '';
  if(!q.trim()) return;
  const needle = q.trim().toLowerCase();
  let hits = 0;
  for(const d of docs){{
    const idx = d.text.toLowerCase().indexOf(needle);
    if(idx < 0) continue;
    hits++;
    const start = Math.max(0, idx - 60), end = Math.min(d.text.length, idx + needle.length + 60);
    const div = document.createElement('div'); div.className = 'hit';
    div.innerHTML = '<div class="p">' + esc(d.path) + '</div>' +
      esc(d.text.slice(start, idx)) + '<mark>' + esc(d.text.slice(idx, idx + needle.length)) +
      '</mark>' + esc(d.text.slice(idx + needle.length, end));
    out.appendChild(div);
  }}
  if(!hits) out.textContent = '没有匹配的资料。';
}}
document.getElementById('s').addEventListener('input', e => render(e.target.value));
</script>
"""


def search_docs(docs: list[dict], query: str) -> list[dict]:
    """与页面同一套匹配规则（小写子串），用于离线功能检查。"""
    q = (query or "").strip().lower()
    if not q:
        return []
    return [d for d in docs if q in (d.get("text") or "").lower()]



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
        root = args.get("root") or "."
        scan = rt.workspace.public_walk(root, want_text=True, max_files=200,
                                        max_bytes=1024 * 1024)
        # 自己的旧产物不再当索引材料，避免递归制造忙碌。
        scan["files"] = [f for f in scan["files"]
                         if not (f["path"].startswith("notes/index-")
                                 or f["path"].startswith("notes/dedupe-")
                                 or f["path"].startswith("notes/search-"))]
        if not scan["files"]:
            raise FlowError("没有可索引的公开文本（目录不存在或为空）")
        rows = [(f["path"], f["bytes"], f.get("lines") or 0) for f in scan["files"]]
        lines = ["# 资料索引", "", "| 文件 | 字节 | 行数 |", "|---|---|---|"]
        lines += [f"| {p} | {b} | {n} |" for p, b, n in rows]
        if scan["truncated"] or scan["skipped"]:
            lines += ["", f"> 只处理了 {len(rows)} 个文件；"
                          f"跳过 {len(scan['skipped'])} 项（私人/链接/超限），"
                          f"结果不完整。"]
        rt.workspace.execute("write", args["out"], {"content": "\n".join(lines) + "\n"})
        return {"path": args["out"], "files": len(rows), "bytes": scan["bytes"],
                "skipped": len(scan["skipped"]), "truncated": scan["truncated"]}
    if tool == "text.dedupe":
        body = rt.workspace.public_text(args["path"])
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
    if tool == "text.search_page":
        import html as _html
        root = args.get("root") or "."
        title = args.get("title") or "资料检索"
        scan = rt.workspace.public_walk(root, want_text=True, max_files=50,
                                        max_bytes=512 * 1024)
        docs = [{"path": f["path"], "text": (f["text"] or "")[:20000]}
                for f in scan["files"]
                if not f["path"].startswith(("notes/index-", "notes/dedupe-",
                                             "notes/search-"))]
        data = json.dumps(docs, ensure_ascii=False).replace("</", "<\\/")
        page = SEARCH_HTML.format(title=_html.escape(title), n=len(docs), data=data)
        rt.workspace.execute("write", args["out"], {"content": page})
        return {"path": args["out"], "docs": len(docs), "bytes": len(page),
                "truncated": scan["truncated"], "skipped": len(scan["skipped"])}
    raise FlowError(tool)


def run_step(rt, step: dict) -> dict:
    """执行单个已登记步骤（供本地工作路径复用同一套权限检查）。"""
    _check(step)
    return _exec(rt, step)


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
