"""边界：私人子树/符号链接/输出逃逸都不能进入模型输入或公开工件。"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from karen import flows                                  # noqa: E402
from karen.local_life import LocalChat                   # noqa: E402
from karen.runtime import Runtime                        # noqa: E402
from karen.workspace import SandboxViolation             # noqa: E402

PASS = FAIL = 0
PUB, PRIV, OUT = "PUBLIC_SENTINEL", "PRIVATE_SENTINEL", "OUTSIDE_SENTINEL"


def check(name, cond, note=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS  {name}  {note}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {note}")


class FakeGen:
    def __init__(self):
        self.inputs = []

    def generate(self, system, user, **kw):
        self.inputs.append(user)
        return {"text": "- 一条占位要点\n- 另一条占位要点\n- 第三条占位要点"}


def setup():
    root = tempfile.mkdtemp()
    outside = tempfile.mkdtemp()
    with open(os.path.join(outside, "secret.txt"), "w", encoding="utf-8") as f:
        f.write(OUT + "\n外部内容\n")
    rt = Runtime(root, offline=True)
    w = rt.workspace
    w.execute("write", "notes/public/a.txt", {"content": PUB + "\n公开内容第一行足够长。\n"})
    w.execute("write", "notes/private/diary.txt", {"content": PRIV + "\n私人内容。\n"})
    os.symlink(os.path.join(outside, "secret.txt"), os.path.join(w.root, "notes/link.txt"))
    os.symlink(outside, os.path.join(w.root, "notes/extdir"))
    return root, outside, rt


def t_walk():
    root, outside, rt = setup()
    try:
        scan = rt.workspace.public_walk("notes", want_text=True)
        text = "\n".join(f.get("text", "") for f in scan["files"])
        check("B1 私人文件不进枚举", PRIV not in text and
              all("private" not in f["path"] for f in scan["files"]), str(scan["skipped"])[:80])
        check("B2 文件链接不跟随", OUT not in text and
              all("link.txt" not in f["path"] for f in scan["files"]))
        check("B3 目录链接不进入", all("extdir" not in f["path"] for f in scan["files"]))
        check("B4 跳过项被如实记录", len(scan["skipped"]) >= 3, str(scan["skipped"]))
    finally:
        rt.close(); shutil.rmtree(root, ignore_errors=True); shutil.rmtree(outside, ignore_errors=True)


def t_index():
    root, outside, rt = setup()
    try:
        res = flows.run_step(rt, {"tool": "text.index", "args": {"out": "notes/index.md"}})
        body = rt.workspace.public_text("notes/index.md")
        check("B5 索引只含公开文件", "notes/public/a.txt" in body and PUB not in body)
        check("B6 索引不含私人/外部", PRIV not in body and OUT not in body and
              "link.txt" not in body and "extdir" not in body)
        check("B7 部分处理被标记", res["skipped"] >= 3 and "跳过" in body, str(res)[:90])
    finally:
        rt.close(); shutil.rmtree(root, ignore_errors=True); shutil.rmtree(outside, ignore_errors=True)


def t_chat_material():
    root, outside, rt = setup()
    try:
        gen = FakeGen()
        chat = LocalChat(rt, gen, None, None)
        chat._local_work("帮我整理一下 notes 里的资料", "notes")
        joined = "\n".join(gen.inputs)
        check("B8 模型输入不含私人标记", PRIV not in joined)
        check("B9 模型输入不含外部标记", OUT not in joined)
        check("B10 模型确实被调用（不是空跑）", bool(gen.inputs))
    finally:
        rt.close(); shutil.rmtree(root, ignore_errors=True); shutil.rmtree(outside, ignore_errors=True)


def t_paths():
    root, outside, rt = setup()
    try:
        for name, fn in (("B11 私人文书直读被拒",
                          lambda: rt.workspace.public_text("notes/private/diary.txt")),
                         ("B12 链接直读被拒",
                          lambda: rt.workspace.public_text("notes/link.txt"))):
            try:
                fn()
                ok = False
            except SandboxViolation:
                ok = True
            check(name, ok)
        try:
            flows.run_step(rt, {"tool": "text.index", "args": {"out": "../escape.md"}})
            ok = False
        except Exception as e:                    # noqa: BLE001
            ok = "escape" in str(e).lower() or "SandboxViolation" in type(e).__name__
        check("B13 输出逃逸被拒", ok)
    finally:
        rt.close(); shutil.rmtree(root, ignore_errors=True); shutil.rmtree(outside, ignore_errors=True)


if __name__ == "__main__":
    t_walk()
    t_index()
    t_chat_material()
    t_paths()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    sys.exit(0 if FAIL == 0 else 1)
