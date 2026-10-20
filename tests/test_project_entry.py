"""项目入口契约：create 分支不再 KeyError，等待分支不建项目。

用真实 `Hub._advance_project` 方法 + 最小 stub，复现审计给出的路径：
`choose()` 返回 reason（没有 basis），旧代码直接取 `pick['basis']` 会抛 KeyError，
而项目其实已经创建 —— 用户看到失败、状态却变了。
"""
import os
import shutil
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from karen.runtime import Runtime                          # noqa: E402
from karen.web import Hub                                  # noqa: E402

PASS = FAIL = 0


def check(name, cond, note=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS  {name}  {note}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {note}")


class FakeProjects:
    def __init__(self):
        self.created = []

    def list(self, status=None):
        return []

    def propose(self):
        return [{"title": "整理需求优先级", "why": "Wiki 里有 open 的问题"}]

    def create(self, *a, **k):
        self.created.append({"args": a, "kwargs": k})
        return {"id": "prj-test01", "status": "running"}

    def advance(self, pid, max_steps=None):
        return {"ok": True, "partial": True, "status": "running",
                "done": ["index"], "pending": 1}


class FakeSched:
    def __init__(self):
        self.added = []
        self.due_calls = 0

    def add(self, *a, **k):
        self.added.append({"args": a, "kwargs": k})

    def run_due(self, handlers):
        self.due_calls += 1
        return []

    def pending(self):
        return []

    def due(self):
        return []


class FakeGen:
    def generate(self, *a, **k):
        return {"text": "## 背景\n需求有三条。\n\n## 需求项\n按项目归档。\n\n## 建议顺序\n先做断网启动。"}


class FakeChat:
    def __init__(self, pick):
        self.pick = pick

    def choose(self, cands):
        return self.pick


def make_hub(pick, *, local=True, activity_on=True, paused=False):
    hub = types.SimpleNamespace(projects=FakeProjects(), sched=FakeSched(),
                                gen=FakeGen(), local_chat=FakeChat(pick),
                                local=local, activity_on=activity_on,
                                display=False, paused=paused)
    hub._dir = tempfile.mkdtemp()
    hub.rt = Runtime(hub._dir, offline=True)
    if paused:
        hub.rt.pause()
    hub.rt.workspace.execute("write", "notes/spec.md",
                             {"content": "# 需求\n资料要能按关键词找到。\n"})
    hub._advance_project = types.MethodType(Hub._advance_project, hub)
    return hub


def drop(hub):
    hub.rt.close()
    shutil.rmtree(hub._dir, ignore_errors=True)


def t_create_branch():
    hub = make_hub({"chosen": {"title": "整理需求优先级", "why": "缺口",
                               "plan": {"capability": "index", "args": {"root": "."},
                                        "reason": "公开资料索引"}},
                    "reason": "Laya 选择 整理需求优先级（0.71）",
                    "signal": "choice", "scores": [{"title": "整理需求优先级", "p": 0.71}]})
    res = Hub._advance_project(hub, {"action": "propose"})
    check("P1 选中候选时创建成功且不抛 KeyError",
          res.get("created") == "prj-test01", str(res)[:80])
    check("P1b 返回里带 reason（不再要求 basis）",
          "reason" in res and "basis" not in res, str(sorted(res)))
    check("P1c 创建后只有一次排程", len(hub.sched.added) == 1 and
          hub.sched.added[0]["args"][2]["action"] == "continue")
    check("P1d 项目确实创建了一次", len(hub.projects.created) == 1)


def t_wait_branch():
    hub = make_hub({"chosen": None, "reason": "Laya 认为先等待（0.72）",
                    "signal": "choice", "scores": [{"title": "wait", "p": 0.72}]})
    res = Hub._advance_project(hub, {"action": "propose"})
    check("P2 等待时不创建项目", not hub.projects.created, str(res)[:60])
    check("P2b 等待原因原样返回", "等待" in str(res.get("waited", "")), str(res)[:60])
    check("P2c 等待时不排程", not hub.sched.added)


def t_running_guard():
    hub = make_hub({"chosen": {"title": "x"}, "reason": "y"})
    hub.projects.list = lambda status=None: [{"id": "prj-run", "status": "running"}]
    res = Hub._advance_project(hub, {"action": "propose"})
    check("P3 已有进行中项目时不新建", not hub.projects.created and
          "进行中" in str(res.get("skipped")), str(res)[:60])


def t_no_basis_references():
    bad = []
    for rel in ("src/karen/web.py", "src/karen/local_life.py", "tools/demo_live.py"):
        s = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        if 'pick["basis"]' in s or "pick['basis']" in s:
            bad.append(rel)
    check("P4 调用方不再引用 choose 的 basis", not bad, str(bad))


def t_pause_blocks_scheduler():
    hub = make_hub({"chosen": {"title": "x"}, "reason": "y"}, paused=True,
                   activity_on=False)
    try:
        Hub._tick(hub)
        check("P5 全局暂停时排程一步都不跑", hub.sched.due_calls == 0,
              f"due_calls={hub.sched.due_calls}")
        hub.rt.resume()
        hub.activity_on = True
        Hub._tick(hub)
        check("P5b 恢复后每个 tick 至多一次", hub.sched.due_calls == 1,
              f"due_calls={hub.sched.due_calls}")
    finally:
        drop(hub)


def t_title_goes_through_will():
    hub = make_hub({"chosen": {"title": "整理工作区资料"}, "reason": "自己选"})
    try:
        res = Hub._advance_project(hub, {"action": "propose", "title": "写一部小说"})
        check("P6 超出能力的标题被拒（不建项目）",
              "unsupported" in res and not hub.projects.created, str(res)[:70])
        res2 = Hub._advance_project(hub, {"action": "propose", "title": "整理工作区资料"})
        check("P6b 支持范围内的标题经内核接受才建",
              res2.get("created") == "prj-test01" and len(hub.projects.created) == 1,
              str(res2)[:70])
    finally:
        drop(hub)


def t_pause_no_side_effect_on_create():
    hub = make_hub({"chosen": {"title": "整理工作区资料"}, "reason": "y"}, paused=True)
    try:
        res = Hub._advance_project(hub, {"action": "propose", "title": "整理工作区资料"})
        check("P7 暂停时用户请求也不越过暂停建项目",
              not hub.projects.created, str(res)[:80])
    finally:
        drop(hub)


if __name__ == "__main__":
    t_create_branch()
    t_wait_branch()
    t_running_guard()
    t_no_basis_references()
    t_pause_blocks_scheduler()
    t_title_goes_through_will()
    t_pause_no_side_effect_on_create()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    sys.exit(0 if FAIL == 0 else 1)
