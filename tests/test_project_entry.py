"""项目入口契约：create 分支不再 KeyError，等待分支不建项目。

用真实 `Hub._advance_project` 方法 + 最小 stub，复现审计给出的路径：
`choose()` 返回 reason（没有 basis），旧代码直接取 `pick['basis']` 会抛 KeyError，
而项目其实已经创建 —— 用户看到失败、状态却变了。
"""
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from karen.web import Hub  # noqa: E402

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
        return {"id": "prj-test01"}


class FakeSched:
    def __init__(self):
        self.added = []

    def add(self, *a, **k):
        self.added.append({"args": a, "kwargs": k})


class FakeGen:
    def generate(self, *a, **k):
        return {"text": "## 背景\n需求有三条。\n\n## 需求项\n按项目归档。\n\n## 建议顺序\n先做断网启动。"}


class FakeChat:
    def __init__(self, pick):
        self.pick = pick

    def choose(self, cands):
        return self.pick


def make_hub(pick):
    return types.SimpleNamespace(projects=FakeProjects(), sched=FakeSched(),
                                 gen=FakeGen(), local_chat=FakeChat(pick))


def t_create_branch():
    hub = make_hub({"chosen": {"title": "整理需求优先级", "why": "缺口"},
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


if __name__ == "__main__":
    t_create_branch()
    t_wait_branch()
    t_running_guard()
    t_no_basis_references()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    sys.exit(0 if FAIL == 0 else 1)
