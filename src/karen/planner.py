"""把一句话对齐到"真的能做"的能力上。

不是关键词决定一切：先看有没有可读材料、要不要参数；缺了就协商，
超范围就说未支持。返回的计划由内核执行（已登记算子），模型不获得执行权。
"""
from __future__ import annotations

import ast
import operator
import os
import re

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg,
       ast.Mod: operator.mod}


def safe_eval(expr: str) -> float:
    """只允许数字与四则/幂/取模，不eval、不访问名字。"""
    node = ast.parse(expr, mode="eval")

    def walk(n):
        if isinstance(n, ast.Expression):
            return walk(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return float(n.value)
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            return OPS[type(n.op)](walk(n.left), walk(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in OPS:
            return OPS[type(n.op)](walk(n.operand))
        raise ValueError("只支持数字与四则运算")

    return walk(node)


def _has_text(target: str | None, workspace) -> bool:
    if not target:
        return False
    try:
        full = workspace._resolve(target)
    except Exception:                             # noqa: BLE001
        return False
    if os.path.isdir(full):
        return bool(workspace.public_walk(target, max_files=1)["files"])
    return os.path.isfile(full)


def understand(text: str, target: str | None, workspace) -> dict:
    """返回 {capability, args, missing, unsupported, reason}。"""
    t = (text or "").strip()
    low = t.lower()

    m = re.search(r"[0-9][0-9+\-*/(). %]*", t)
    if m and re.search(r"[+\-*/%]", m.group(0)) and re.search(r"\d", m.group(0)):
        expr = m.group(0).strip()
        try:
            val = safe_eval(expr)
            return {"capability": "arithmetic", "args": {"expr": expr, "value": val},
                    "reason": f"算术：{expr} = {val}"}
        except Exception:                          # noqa: BLE001
            pass

    if "去重" in t or "dedupe" in low:
        if not _has_text(target, workspace):
            return {"capability": "dedupe", "missing": "需要指定一个具体的文本文件",
                    "reason": "去重要有材料"}
        return {"capability": "dedupe", "args": {"path": target}, "reason": "去重比较"}

    if "索引" in t or "index" in low or ("资料" in t and "整理" in t):
        return {"capability": "index", "args": {}, "reason": "公开资料索引"}

    if any(k in t for k in ("总结", "要点", "摘录", "整理")):
        if not _has_text(target, workspace):
            return {"capability": "summarize", "missing": "需要指定文件或目录",
                    "reason": "摘要要有材料"}
        return {"capability": "summarize", "args": {"path": target}, "reason": "抽取式摘要"}

    return {"capability": None, "unsupported": True,
            "reason": "当前只会：建立资料索引、比较去重、抽取要点、确定性算术"}


def steps_for(capability: str, args: dict, out_slug: str) -> list[dict]:
    """把能力翻成已登记步骤；完成标准各自不同。"""
    if capability == "index":
        return [{"id": "index", "tool": "text.index",
                 "args": {"out": f"notes/index-{out_slug}.md"}}]
    if capability == "dedupe":
        return [{"id": "dedupe-exact", "tool": "text.dedupe",
                 "args": {"path": args["path"], "out": f"notes/dedupe-{out_slug}.md",
                          "mode": "exact"}},
                {"id": "dedupe-norm", "tool": "text.dedupe",
                 "args": {"path": args["path"], "out": f"notes/dedupe-{out_slug}-norm.md",
                          "mode": "normalized"}}]
    if capability == "summarize":
        return [{"id": "read", "tool": "workspace.read", "args": {"path": args["path"]}}]
    return []
