#!/usr/bin/env python3
"""本地认知层与持续生活的离线测试。

模型权重不参与这些用例：替身只验证清单、边界、Wiki、流程与项目状态机。
真实模型的运行状态记录在报告里，不用这里的通过冒充。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import flows, localstack, project, wiki as wikimod   # noqa: E402
from karen.runtime import Runtime                                # noqa: E402

R = []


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


def fresh():
    d = tempfile.mkdtemp(prefix="karen-local-")
    os.environ["KAREN_SPEND_DB"] = os.path.join(d, "spend.db")
    rt = Runtime(d, offline=True, fixture=False)
    return d, rt


def fake_manifest(tmp: str, *, with_files: bool = True) -> dict:
    w = os.path.join(tmp, "w.gguf")
    if with_files:
        open(w, "wb").write(b"x" * 16)
    binp = os.path.join(tmp, "llama-server")
    if with_files:
        open(binp, "wb").write(b"#!/bin/sh\n")
        os.chmod(binp, 0o755)
    return {
        "schema": 1,
        "generation": {"name": "test-model", "quant": "Q4", "license": "apache-2.0",
                       "ngl": 0, "ctx": 512, "threads": 2,
                       "files": [{"path": w, "size": 16, "sha256": None}] if with_files else
                                [{"path": os.path.join(tmp, "missing.gguf"), "size": 1}]},
        "decision": {"model": "convaiinnovations/laya", "license": "apache-2.0",
                     "python": os.path.join(tmp, "nopython")},
        "runtime": {"binary": binp, "version": "0.7.0-dev"},
        "templates": {"version": "qwen-chat-1", "chat": "<|im_start|>system\n{s}\n<|im_end|>"
                                                     "<|im_start|>user\n{u}\n<|im_end|>"
                                                     "<|im_start|>assistant\n",
                      "stop": ["<|im_end|>"]},
        "interface": "local-1",
        "rules": "0.1001",
    }


# ---------------------------------------------------------------- L1
def manifest_is_strict() -> str:
    d = tempfile.mkdtemp()
    try:
        p = os.path.join(d, "bad.json")
        json.dump({"schema": 1}, open(p, "w"))
        try:
            localstack.load_manifest(p)
        except localstack.LocalUnavailable as e:
            return f"缺字段被拒绝：{str(e)[:40]}"
        raise AssertionError("缺字段的清单被接受了")
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- L2
def verify_reports_missing_weights() -> str:
    d = tempfile.mkdtemp()
    try:
        m = fake_manifest(d, with_files=False)
        v = localstack.verify(m)
        assert not v["ok"] and any("权重" in p for p in v["problems"]), v
        return f"缺失如实报告：{v['problems'][0]}"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- L3
def no_cloud_fallback() -> str:
    d = tempfile.mkdtemp()
    try:
        m = fake_manifest(d, with_files=False)
        gen = localstack.LocalGen(m, port=8799)
        try:
            gen.start(timeout=3)
        except localstack.LocalUnavailable:
            return "本地不可用时报 LocalUnavailable，不回落云端"
        raise AssertionError("本地不可用却启动了别的东西")
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- L4
def wiki_keeps_sources_and_privacy() -> str:
    d = tempfile.mkdtemp()
    try:
        w = wikimod.Wiki(os.path.join(d, "wiki"))
        w.write("mint-care", "薄荷浇水判断", "土面两厘米干了再浇，避免根腐。",
                source="field-test/2026-03", version="2", confidence="fact")
        w.write("diary", "私人记录", "今天很难过，不想说。", visibility="private")
        assert w.read("mint-care")["meta"]["source"] == "field-test/2026-03"
        assert len(w.all()) == 1, "私人笔记默认出现在列表里"
        assert len(w.all(include_private=True)) == 2
        hits = w.search("浇水土干")
        assert hits and hits[0]["slug"] == "mint-care", hits
        assert w.search("难过") == [], "私人笔记被检索到了"
        w.supersede("mint-care", "mint-care-2", "补充了季节差异")
        assert w.read("mint-care")["confidence"] == "stale"
        assert "已被" in w.read("mint-care")["body"]
        return "来源/版本/私人隔离/stale 替换均生效"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- L5
def flows_are_restricted() -> str:
    d, rt = fresh()
    try:
        f = flows.Flow(rt, {"id": "f1", "steps": [
            {"id": "s1", "tool": "workspace.write",
             "args": {"path": "notes/a.md", "content": "第一行"}},
            {"id": "s2", "tool": "workspace.read", "args": {"path": "notes/a.md"}}]})
        r1 = f.run()
        assert r1["ok"], r1
        assert os.path.exists(os.path.join(rt.workspace.root, "notes/a.md"))
        # 重跑跳过已完成步骤
        assert f.run()["ok"] and f.pending() == 0

        bad = flows.Flow(rt, {"id": "f2", "steps": [
            {"id": "x", "tool": "shell.exec", "args": {"cmd": "rm -rf /"}}]},
            os.path.join(d, "flows", "f2.json"))
        r2 = bad.run()
        assert not r2["ok"] and "未获准" in r2["error"], r2
        return "只允许 workspace 工具；未获准工具明确失败；重跑幂等"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- L6
def project_loop_produces_artifact() -> str:
    d, rt = fresh()
    try:
        w = wikimod.Wiki(os.path.join(d, "wiki"))
        ps = project.Projects(rt, w)
        p = ps.create("写一份房间观察", "验证闭环",
                      [{"id": "w", "tool": "workspace.write",
                        "args": {"path": "notes/obs.md", "content":
                                 "# 房间观察\n\n## 现象\n薄荷土还湿，叶片挺立。\n\n"
                                 "## 依据\n上次补水是昨天，土色偏深。\n\n"
                                 "## 结论\n今天不补水，明早再看。\n"}}],
                      origin="seed", artifact="notes/obs.md")
        r = ps.advance(p["id"])
        assert r["ok"] and r["status"] == "done", r
        assert os.path.exists(os.path.join(rt.workspace.root, "notes/obs.md"))
        p2 = ps.get(p["id"])
        assert p2["wiki"] and os.path.exists(p2["wiki"])
        assert ps.wait_or_none() is None, "没有进行中项目时不应返回任务"
        return "项目产出工件并写入 Wiki；完成后进入等待"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- L7
def project_records_failure() -> str:
    d, rt = fresh()
    try:
        w = wikimod.Wiki(os.path.join(d, "wiki"))
        ps = project.Projects(rt, w)
        p = ps.create("会被拒绝的项目", "验证失败记录",
                      [{"id": "bad", "tool": "workspace.read",
                        "args": {"path": "../outside.txt"}}])
        r = ps.advance(p["id"])
        assert not r["ok"]
        p2 = ps.get(p["id"])
        assert p2["failures"] and p2["next_steps"], p2
        return f"失败被记录并给出后续：{p2['next_steps'][0]}"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- L8
def status_is_honest() -> str:
    d = tempfile.mkdtemp()
    try:
        m = fake_manifest(d)
        s = localstack.status(m)
        assert s["generation"]["model"] == "test-model"
        assert s["decision"]["available"] is False, s
        assert s["verify"]["ok"] is False, "不该声称一切就绪"
        return f"生成权重就绪；Laya 明确不可用（{s['decision']['reason']}）"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main():
    check("L1", "清单缺字段被拒绝", manifest_is_strict)
    check("L2", "缺失权重如实报告", verify_reports_missing_weights)
    check("L3", "本地不可用时不回落云端", no_cloud_fallback)
    check("L4", "Wiki 来源/版本/私人隔离", wiki_keeps_sources_and_privacy)
    check("L5", "流程只允许获准工具", flows_are_restricted)
    check("L6", "项目闭环产出工件", project_loop_produces_artifact)
    check("L7", "项目失败被记录", project_records_failure)
    check("L8", "状态如实（不假装就绪）", status_is_honest)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
