"""入口约束：哈希拒绝、运行时版本、等待语义、跨进程恢复。

这些用真实文件与真实 schedule，不用替身模型；只有 Laya 用假对象，
因为要验证的是内核怎么用信号，而不是模型本身。
"""
import copy
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from karen import flows, localstack  # noqa: E402
from karen.runtime import Runtime    # noqa: E402

PASS = FAIL = 0


def check(name, cond, note=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS  {name}  {note}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {note}")


def t_hash():
    m = localstack.load_manifest()
    src = m["decision"]["files"][-1]
    tmp = tempfile.mkdtemp()
    dst = os.path.join(tmp, os.path.basename(src["path"]))
    shutil.copy2(src["path"], dst)
    with open(dst, "r+b") as f:
        f.seek(200)
        b = f.read(1)
        f.seek(200)
        f.write(bytes([b[0] ^ 0x01]))
    m2 = copy.deepcopy(m)
    m2["decision"]["files"] = [dict(src, path=dst)]
    m2["decision"]["local_dir"] = tmp
    v = localstack.verify(m2, check_hash=True)
    check("L9 同大小篡改被哈希拒绝", (not v["ok"]) and "sha256" in " ".join(v["problems"]),
          str(v["problems"][:1]))
    shutil.rmtree(tmp, ignore_errors=True)


def t_start_blocks():
    m = localstack.load_manifest()
    tmp = tempfile.mkdtemp()
    fake = os.path.join(tmp, "fake.gguf")
    open(fake, "wb").write(b"x" * 2048)
    m2 = copy.deepcopy(m)
    m2["generation"]["files"] = [{"path": fake, "size": 2048, "sha256": "0" * 64}]
    try:
        localstack.LocalGen(m2, port=8798).start(timeout=3)
        ok = False
    except localstack.LocalUnavailable as e:
        ok = "校验失败" in str(e)
    check("L10 加载路径拒绝坏权重", ok)
    shutil.rmtree(tmp, ignore_errors=True)


class FakeLaya:
    def __init__(self, probs):
        self.probs = probs

    def decide(self, state, q, **kw):
        return {"ok": True, "choice": max(self.probs, key=self.probs.get),
                "probabilities": self.probs}


def t_wait():
    from karen import local_life
    from karen.runtime import Runtime
    tmp = tempfile.mkdtemp()
    rt = Runtime(tmp, offline=True)
    lc = local_life.LocalChat(rt, None, FakeLaya({"wait": 0.9, "写笔记": 0.08}), None)
    r = lc.choose([{"title": "写笔记", "why": "缺口"}])
    check("L11 模型说等待时内核不强推项目", r["chosen"] is None,
          r["reason"][:24])
    lc2 = local_life.LocalChat(rt, None, FakeLaya({"wait": 0.2, "写笔记": 0.7}), None)
    r2 = lc2.choose([{"title": "写笔记", "why": "缺口"}])
    check("L11b 有明确信号时按信号选", r2["chosen"] is not None)
    shutil.rmtree(tmp, ignore_errors=True)


def t_resume():
    tmp = tempfile.mkdtemp()
    os.makedirs(os.path.join(tmp, "flows"), exist_ok=True)
    rt = Runtime(tmp, offline=True)
    steps = [{"id": "a", "tool": "workspace.write", "args": {"path": "x.md", "content": "A"}},
             {"id": "b", "tool": "workspace.write", "args": {"path": "x.md", "content": "AB"}}]
    f1 = flows.Flow(rt, {"id": "f1", "steps": steps}, os.path.join(tmp, "flows", "f1.json"))
    r1 = f1.run(max_steps=1)
    f2 = flows.Flow(rt, {"id": "f1", "steps": steps}, os.path.join(tmp, "flows", "f1.json"))
    r2 = f2.run()
    check("L12 一步一停后能接着做完", r1.get("partial") and r2["ok"] and r2["done"] == ["a", "b"],
          f"{r1.get('done')} -> {r2.get('done')}")
    got = rt.workspace.execute("read", "x.md").get("text")
    check("L12b 工件是最后一步的内容", got == "AB", repr(got)[:20])
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    t_hash()
    t_start_blocks()
    t_wait()
    t_resume()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    sys.exit(0 if FAIL == 0 else 1)
