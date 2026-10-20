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


def safe_eval(expr: str, *, max_len: int = 40) -> float:
    """只允许数字与四则/幂/取模，不eval、不访问名字，带长度/深度/量级上界。"""
    if len(expr) > max_len:
        raise ValueError("表达式过长")
    node = ast.parse(expr, mode="eval")
    depth = 0

    def walk(n):
        nonlocal depth
        depth += 1
        if depth > 8:
            raise ValueError("嵌套过深")
        if isinstance(n, ast.Expression):
            return walk(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return float(n.value)
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            left, right = walk(n.left), walk(n.right)
            if isinstance(n.op, ast.Pow) and abs(right) > 8:
                raise ValueError("指数过大")
            out = OPS[type(n.op)](left, right)
            if abs(out) > 1e9:
                raise ValueError("结果过大")
            return out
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
    if not target:
        mpath = re.search(r"((?:notes|docs|src|out|projects)/[\w\-./]+)", t)
        if mpath:
            target = mpath.group(1).rstrip("，。,.!?！？")

    # 否定句不是执行请求
    if re.search(r"(别|不要|不用|不需要|先不).{0,8}(索引|整理|去重|总结)", t):
        return {"capability": None, "unsupported": True,
                "reason": "这句是否定/不做，按聊天处理，不执行"}

    # 算术：必须明确是算式请求，且不能从日期/路径/句中数字里截取
    looks_math = bool(re.search(r"(算|等于|多少|=|计算)", t))
    date_like = bool(re.search(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}", t))
    core = re.sub(r"(帮我)?(算一下|计算|算算|请问|请|等于多少|是多少|等于|多少|呢|？|\?)", "", t).strip()
    expr_match = re.fullmatch(r"([0-9][0-9+\-*/(). %]{2,40})", core)
    if looks_math and not date_like and expr_match:
        expr = expr_match.group(1).strip()
        if expr.count("(") != expr.count(")") or not re.search(r"[+\-*/%]", expr):
            return {"capability": None, "unsupported": True, "reason": "不是完整算式"}
        try:
            val = safe_eval(expr, max_len=40)
            return {"capability": "arithmetic", "args": {"expr": expr, "value": val},
                    "reason": f"算术：{expr} = {val}"}
        except Exception:                          # noqa: BLE001
            return {"capability": None, "unsupported": True, "reason": "算式超出支持范围"}

    if "去重" in t or "dedupe" in low:
        if target:
            try:
                full = workspace._resolve(target)
            except Exception:                     # noqa: BLE001
                full = ""
            if full and os.path.isdir(full):
                return {"capability": "dedupe", "missing": "去重需要一个具体文件，不是目录",
                        "reason": "目录不能直接去重"}
        if not _has_text(target, workspace):
            return {"capability": "dedupe", "missing": "需要指定一个具体的文本文件",
                    "reason": "去重要有材料"}
        return {"capability": "dedupe", "args": {"path": target}, "reason": "去重比较"}

    if "索引" in t or "index" in low or ("资料" in t and "整理" in t):
        scope = target or "."
        return {"capability": "index", "args": {"root": scope}, "reason": f"公开资料索引（范围 {scope}）"}

    if ("搜索" in t or "检索" in t or "查找" in t):
        scope = target or "."
        return {"capability": "search_page", "args": {"root": scope},
                "reason": f"离线检索小样（范围 {scope}）"}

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
        step = {"id": "index", "tool": "text.index",
                "args": {"out": f"notes/index-{out_slug}.md"}}
        if args.get("root"):
            step["args"]["root"] = args["root"]
        return [step]
    if capability == "search_page":
        step = {"id": "search", "tool": "text.search_page",
                "args": {"root": args.get("root") or ".",
                         "out": f"notes/search-{out_slug}.html"}}
        return [step]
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
