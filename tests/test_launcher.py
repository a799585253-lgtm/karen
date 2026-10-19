#!/usr/bin/env python3
"""Launcher argument passing. No model, no network: python3 is a stub that only
prints the argv it received."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "..", "bin", "karen")
R = []

STUB = """#!/usr/bin/env bash
printf 'ARGV:'
for a in "$@"; do printf ' [%s]' "$a"; done
printf '\\n'
"""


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


def run(args: list[str]) -> list[str]:
    d = tempfile.mkdtemp(prefix="karen-launch-")
    try:
        stub = os.path.join(d, "python3")
        open(stub, "w").write(STUB)
        os.chmod(stub, os.stat(stub).st_mode | stat.S_IEXEC)
        env = {**os.environ, "KAREN_HOME": os.path.join(d, "home"),
               "PATH": d + os.pathsep + os.environ.get("PATH", "")}
        env.pop("KAREN_MODEL_API_KEY", None)
        out = subprocess.run([BIN, *args], capture_output=True, text=True,
                             env=env, timeout=30).stdout
        line = [ln for ln in out.splitlines() if ln.startswith("ARGV:")][0]
        import re
        return re.findall(r"\[([^\]]*)\]", line)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def no_empty_argument() -> str:
    for case in (["day"], ["day", "--live"], ["day", "--steps", "2"],
                 ["day", "--live", "--steps", "2"]):
        argv = run(case)
        assert "" not in argv, f"{case} passed an empty argument: {argv}"
    return "四种组合均无空实参"


def live_filters_flag_keeps_state() -> str:
    argv = run(["day", "--live"])
    assert "--live" not in argv, argv
    assert "--model-config" in argv, argv
    assert "--state" in argv, argv
    return " --live 被移除，--model-config 保留"


def steps_value_survives() -> str:
    argv = run(["day", "--live", "--steps", "2"])
    assert argv[argv.index("--steps") + 1] == "2", argv
    assert "--live" not in argv, argv
    return "--steps 2 完整保留"


def offline_path_unchanged() -> str:
    argv = run(["day", "--steps", "2"])
    assert "--offline" in argv and "--steps" in argv, argv
    assert argv[argv.index("--steps") + 1] == "2", argv
    return "非 live 仍走 --offline，参数不变"


def other_subcommands_untouched() -> str:
    argv = run(["balance"])
    assert argv[-2:] == ["budget", "--state"] or "budget" in argv, argv
    return "balance 仍转发到 budget"


def missing_config_degrades_offline() -> str:
    """A packaged install has no config; --live must not traceback."""
    d = tempfile.mkdtemp(prefix="karen-nocfg-")
    try:
        env = {**os.environ, "KAREN_HOME": d,
               "PYTHONPATH": os.path.join(os.path.dirname(HERE), "src")}
        env.pop("KAREN_MODEL_API_KEY", None)
        p = subprocess.run(
            [sys.executable, "-m", "karen.cli", "day", "--state", d,
             "--model-config", os.path.join(d, "absent.json"), "--steps", "1"],
            capture_output=True, text=True, env=env, timeout=60)
        assert p.returncode == 0, p.stderr[-300:]
        assert "模型配置不可用" in p.stdout, p.stdout
        assert "Traceback" not in p.stderr, p.stderr[-300:]
        assert "模式 离线" in p.stdout, p.stdout
        return "缺配置时转离线，退出码 0"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main():
    check("L1", "无空实参", no_empty_argument)
    check("L2", "live 过滤正确", live_filters_flag_keeps_state)
    check("L3", "steps 值保留", steps_value_survives)
    check("L4", "离线路径不变", offline_path_unchanged)
    check("L5", "其他子命令不受影响", other_subcommands_untouched)
    check("L6", "缺配置不崩", missing_config_degrades_offline)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    json.dump([{"id": i, "ok": ok, "detail": d} for i, ok, d in R],
              open(os.path.join(HERE, "launcher_results.json"), "w"),
              ensure_ascii=False, indent=1)
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
