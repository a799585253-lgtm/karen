"""训练准备：配置严格性、真实数据、调用实参、dry-run 不碰 GPU。"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import train_config as tc          # noqa: E402
import train_gen                   # noqa: E402
import laya_head                   # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS  {name}  {detail}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {detail}")


def bad(cfg, schema="gen"):
    d = tempfile.mkdtemp(prefix="KAREN_CFG_")
    p = os.path.join(d, "c.yaml")
    import yaml
    with open(p, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True)
    try:
        tc.load(p, schema)
    except SystemExit as e:
        return str(e)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    return ""


def main():
    import subprocess
    import yaml
    if not os.path.exists(os.path.join(ROOT, "training", "data", "train.jsonl")):
        subprocess.run([sys.executable, os.path.join(ROOT, "tools", "eval_scenarios.py"),
                        "--build"], check=True, cwd=ROOT)
    gen_p = os.path.join(ROOT, "training", "unsloth_sft.yaml")
    head_p = os.path.join(ROOT, "training", "laya_finetune.yaml")
    gen = yaml.safe_load(open(gen_p, encoding="utf-8"))
    head = yaml.safe_load(open(head_p, encoding="utf-8"))

    eff = tc.effective(gen, {"steps": 4})
    check("CLI 覆盖 steps 生效", eff["steps"] == 4, str(eff["steps"]))
    check("输出为 training/out 绝对路径",
          eff["out"].startswith(os.path.join(ROOT, "training", "out")), eff["out"])
    check("数据为真实 train.jsonl", eff["data"].endswith("training/data/train.jsonl"), eff["data"])

    stats = tc.inspect_gen(eff["data"])
    check("gen 数据可读且有标签", stats["rows"] >= 3 and stats["labeled"] >= 3, str(stats))

    heff = tc.effective_head(tc.load(head_p, "head"))
    hstats = tc.inspect_head(heff["data"], heff["eval"])
    check("head 数据可读且分组不泄漏",
          hstats["train_labeled"] >= 3 and hstats["eval_labeled"] >= 3, str(hstats))
    check("head 标签来自 decision.verdict",
          hstats["labels"] == {"accept": 8, "negotiate": 7, "decline": 7}, str(hstats["labels"]))
    hrows = laya_head.load_rows(heff["data"])
    check("laya_head 实际加载器读到标签",
          len(hrows) == hstats["train_labeled"]
          and all(r.get("_label") in tc.LABELS for r in hrows), str(len(hrows)))

    captured = {}

    def stub(*a, **k):
        captured.update(k)
        captured["pos"] = a
        return 0

    old_argv, old_train = sys.argv, train_gen.train
    try:
        train_gen.train = stub
        sys.argv = ["train_gen.py", "--config", gen_p, "--steps", "4"]
        rc = train_gen.main()
    finally:
        train_gen.train = old_train
        sys.argv = old_argv
    check("实际调用收到配置实参",
          rc == 0 and captured.get("pos", (None, None))[1] == 4
          and captured.get("data_file") == eff["data"]
          and captured.get("out_dir") == eff["out"], str(captured)[:110])

    import tempfile
    cfg2 = yaml.safe_load(open(gen_p, encoding="utf-8"))
    cfg2["lora"]["r"] = 4
    d2 = tempfile.mkdtemp(prefix="KAREN_CFG2_")
    p2 = os.path.join(d2, "c.yaml")
    with open(p2, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg2, f, allow_unicode=True)
    captured.clear()
    old_argv = sys.argv
    try:
        train_gen.train = stub
        sys.argv = ["train_gen.py", "--config", p2, "--steps", "2"]
        rc = train_gen.main()
    finally:
        train_gen.train = old_train
        sys.argv = old_argv
        shutil.rmtree(d2, ignore_errors=True)
    check("配置 lora.r 变更进入调用实参",
          rc == 0 and captured.get("lora_r") == 4
          and captured.get("pos", (None, None))[1] == 2, str(captured)[:110])

    for name, mut in [
        ("缺字段", lambda c: c.pop("training")),
        ("bool 冒充 int", lambda c: c["lora"].__setitem__("r", True)),
        ("嵌套未知键", lambda c: c["lora"].__setitem__("bogus", 1)),
        ("auto_promote true", lambda c: c.__setitem__("auto_promote", True)),
        ("输出越界", lambda c: c["output"].__setitem__("dir", "../../models/x")),
        ("target_modules 非字符串", lambda c: c["lora"].__setitem__("target_modules", [1])),
    ]:
        c = yaml.safe_load(open(gen_p, encoding="utf-8"))
        mut(c)
        msg = bad(c)
        check("拒绝：" + name, bool(msg), msg[:60])

    h = yaml.safe_load(open(head_p, encoding="utf-8"))
    h["base_model"] = "other/model"
    check("拒绝：head 编码器不符", bool(bad(h, "head")), bad(h, "head")[:60])

    old_cwd = os.getcwd()
    try:
        os.chdir("/tmp")
        eff2 = tc.effective(tc.load(gen_p, "gen"), {})
    finally:
        os.chdir(old_cwd)
    check("从其他 cwd 输出仍归 training/out",
          eff2["out"] == os.path.join(ROOT, "training", "out", "gen-sft"), eff2["out"])

    old_argv = sys.argv
    try:
        sys.argv = ["train_gen.py", "--dry-run"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = train_gen.main()
    finally:
        sys.argv = old_argv
    check("无 config 的 dry-run 不导入 torch",
          rc == 0 and "torch" not in sys.modules, buf.getvalue()[:80].replace("\n", " "))

    old_argv = sys.argv
    try:
        sys.argv = ["laya_head.py", "--config", head_p, "--dry-run"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = laya_head.main()
    finally:
        sys.argv = old_argv
    out = buf.getvalue()
    check("head dry-run 读取统计不加载模型",
          rc == 0 and "数据：" in out and "train_labeled" in out, out.splitlines()[-1][:70])

    print(f"\n{PASS}/{PASS + FAIL} passed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
