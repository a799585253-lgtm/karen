"""固定的本地认知组件：本地生成模型 + Laya 决策模型。

三条硬规则：

1. **清单锁定**。权重文件、运行时版本、模板、接口与规则版本都写在
   `config/local-models.lock.json` 里，带 sha256。运行期只读这份清单。
2. **不回落云端**。本地模型不可用时抛 `LocalUnavailable`，调用方必须如实说明；
   不会偷偷改用云 API。
3. **权重共享、实例隔离**。模型文件在共享目录，实例只保存自己的状态与历史。

生成模型是 llama.cpp 的 server（GGUF, Q4_K_M）；决策模型是 Laya 的非自回归
多语言 checkpoint，跑在独立 venv 里，通过 stdin/stdout 的 JSON 桥调用。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import urllib.error
import urllib.request

DEFAULT_MANIFEST = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "config", "local-models.lock.json")

REQUIRED_KEYS = ("schema", "generation", "decision", "runtime", "templates", "interface", "rules")


class LocalUnavailable(RuntimeError):
    code = "LOCAL_UNAVAILABLE"


def sha256_file(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def load_manifest(path: str | None = None) -> dict:
    p = path or DEFAULT_MANIFEST
    if not os.path.exists(p):
        raise LocalUnavailable(f"清单不存在：{p}")
    m = json.load(open(p, encoding="utf-8"))
    missing = [k for k in REQUIRED_KEYS if k not in m]
    if missing:
        raise LocalUnavailable(f"清单缺字段：{missing}")
    return m


def verify(manifest: dict, *, check_hash: bool = False) -> dict:
    """核对清单与磁盘。hash 校验很贵（几个 GB），默认只查存在与大小。"""
    problems: list[str] = []
    gen = manifest["generation"]
    for f in gen.get("files", []):
        path = f["path"]
        if not os.path.exists(path):
            problems.append(f"缺少权重 {os.path.basename(path)}")
            continue
        size = os.path.getsize(path)
        if f.get("size") and size != f["size"]:
            problems.append(f"{os.path.basename(path)} 大小不符：{size} != {f['size']}")
        if check_hash and f.get("sha256"):
            if sha256_file(path) != f["sha256"]:
                problems.append(f"{os.path.basename(path)} sha256 不符")
    rt = manifest["runtime"]
    if not os.path.exists(rt["binary"]):
        problems.append("缺少 llama.cpp 运行时")
    dec = manifest["decision"]
    if not os.path.exists(dec.get("python", "")):
        problems.append("缺少 Laya 运行环境（venv python）")
    return {"ok": not problems, "problems": problems}


class LocalGen:
    """llama.cpp server 的生命周期与一次生成。"""

    def __init__(self, manifest: dict, *, port: int = 8731, ngl: int | None = None,
                 ctx: int | None = None):
        self.m = manifest["generation"]
        self.rt = manifest["runtime"]
        self.templates = manifest["templates"]
        self.port = port
        self.ngl = self.m.get("ngl", 99) if ngl is None else ngl
        self.ctx = ctx or self.m.get("ctx", 4096)
        self.proc: subprocess.Popen | None = None
        self.log_path = os.path.expanduser(
            f"~/.local/share/karen/logs/localgen-{port}.log")

    # ------------------------------------------------------------ lifecycle
    def start(self, timeout: float = 120.0) -> dict:
        if self.proc and self.proc.poll() is None:
            return {"started": True, "pid": self.proc.pid}
        first = self.m["files"][0]["path"]
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        log = open(self.log_path, "ab")
        env = {**os.environ,
               "LD_LIBRARY_PATH": self.rt.get("lib_dir", os.path.dirname(self.rt["binary"]))}
        cmd = [self.rt["binary"], "-m", first, "--host", "127.0.0.1",
               "--port", str(self.port), "-c", str(self.ctx), "-ngl", str(self.ngl),
               "--no-webui", "-t", str(self.m.get("threads", 8))]
        try:
            self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env)
        except OSError as e:
            raise LocalUnavailable(f"运行时无法启动：{e}") from e
        deadline = time.time() + timeout
        import socket
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise LocalUnavailable(f"llama-server 退出：{self.log_path}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=2):
                    return {"started": True, "pid": self.proc.pid, "seconds":
                            round(timeout - (deadline - time.time()), 1)}
            except OSError:
                time.sleep(1.0)
        raise LocalUnavailable(f"llama-server 未在 {timeout}s 内就绪：{self.log_path}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    # ------------------------------------------------------------ generate
    def chat_prompt(self, system: str, user: str) -> str:
        t = self.templates["chat"]
        return t.format(system=system.strip(), user=user.strip())

    def generate(self, system: str, user: str, *, max_tokens: int = 256,
                 temperature: float = 0.7) -> dict:
        if not self.alive():
            self.start()
        body = json.dumps({
            "prompt": self.chat_prompt(system, user),
            "n_predict": max_tokens,
            "temperature": temperature,
            "stop": self.templates.get("stop", ["<|im_end|>"]),
            "stream": False,
        }).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/completion", body,
                                     {"Content-Type": "application/json"})
        t0 = time.time()
        last = None
        for _ in range(90):                       # 模型加载期间 /completion 会 503
            try:
                with urllib.request.urlopen(req, timeout=300) as r:   # noqa: S310
                    data = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code != 503:
                    raise
                last = e
                time.sleep(2.0)
        else:
            raise LocalUnavailable(f"模型一直未就绪：{last}")
        return {"text": (data.get("content") or "").strip(),
                "tokens": data.get("tokens_predicted"),
                "seconds": round(time.time() - t0, 2)}


class Laya:
    """Laya 决策模型，通过独立 venv 的桥进程调用（不占本进程的依赖）。"""

    def __init__(self, manifest: dict):
        self.d = manifest["decision"]
        self.bridge = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), "tools", "laya_bridge.py")

    def available(self) -> tuple[bool, str]:
        if not os.path.exists(self.d.get("python", "")):
            return False, "Laya venv 不存在"
        if not os.path.exists(self.bridge):
            return False, "缺少 laya_bridge.py"
        try:
            out = subprocess.run([self.d["python"], self.bridge, "--probe"],
                                 capture_output=True, text=True, timeout=60)
            obj = json.loads(out.stdout or "{}")
            return bool(obj.get("ok")), obj.get("reason", "")
        except Exception as e:                    # noqa: BLE001
            return False, f"{type(e).__name__}"

    def decide(self, state: str, question: dict, *, timeout: float = 120) -> dict:
        """question: {"type":"choice","options":[...]} 或 {"type":"noul","proposition":"..."}"""
        payload = json.dumps({"model": self.d["model"], "state": state,
                              "question": question}, ensure_ascii=False)
        env = {**os.environ}
        if os.environ.get("KAREN_HF_ENDPOINT"):
            env["HF_ENDPOINT"] = os.environ["KAREN_HF_ENDPOINT"]
        out = subprocess.run([self.d["python"], self.bridge],
                             input=payload, capture_output=True, text=True,
                             timeout=timeout, env=env)
        try:
            obj = json.loads(out.stdout)
        except Exception:                         # noqa: BLE001
            raise LocalUnavailable(f"Laya 桥输出不可解析：{out.stderr[-200:]}")
        if not obj.get("ok"):
            raise LocalUnavailable(obj.get("error") or "Laya 决策失败")
        return obj


def status(manifest: dict) -> dict:
    """给界面/报告看的真实状态，不推测、不假装。"""
    v = verify(manifest)
    gen = manifest["generation"]
    laya = Laya(manifest)
    ok_l, why_l = laya.available()
    return {
        "generation": {"model": gen["name"], "quant": gen.get("quant"),
                       "license": gen.get("license"), "ngl": gen.get("ngl"),
                       "files": len(gen.get("files", [])),
                       "weights_ok": all(os.path.exists(f["path"]) for f in gen.get("files", [])),
                       "runtime": manifest["runtime"].get("version")},
        "decision": {"model": manifest["decision"].get("model"),
                     "license": manifest["decision"].get("license"),
                     "available": ok_l, "reason": why_l},
        "lock": {"templates": manifest["templates"].get("version"),
                 "interface": manifest["interface"], "rules": manifest["rules"]},
        "verify": v,
    }
