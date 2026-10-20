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


def _cache_path() -> str:
    d = os.path.expanduser("~/.local/share/karen")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "model-hashes.json")


def cached_sha256(path: str) -> str:
    """按 (size, mtime) 缓存 sha256：同大小替换也会因 mtime 变化而重算。"""
    st = os.stat(path)
    key = f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}"
    try:
        cache = json.load(open(_cache_path(), encoding="utf-8"))
    except Exception:                                # noqa: BLE001
        cache = {}
    if cache.get(key):
        return cache[key]
    h = sha256_file(path)
    cache[key] = h
    try:
        json.dump(cache, open(_cache_path(), "w", encoding="utf-8"))
    except Exception:                                # noqa: BLE001
        pass
    return h


def _check_runtime(rt: dict, problems: list[str]) -> None:
    bin_ = rt.get("binary", "")
    if not os.path.exists(bin_):
        problems.append("缺少 llama.cpp 运行时")
        return
    want = (rt.get("version") or "").strip()
    if not want:
        problems.append("清单没有运行时版本")
        return
    try:
        out = subprocess.run([bin_, "--version"], capture_output=True, text=True,
                             timeout=20,
                             env={**os.environ,
                                  "LD_LIBRARY_PATH": rt.get("lib_dir", os.path.dirname(bin_))})
        got = (out.stdout + out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr) else ""
    except Exception as e:                           # noqa: BLE001
        problems.append(f"运行时版本读不到：{type(e).__name__}")
        return
    if want.split()[0] not in got and want not in got:
        problems.append(f"运行时版本不符：清单 {want} / 实际 {got[:60]}")


def verify(manifest: dict, *, check_hash: bool = True) -> dict:
    """核对清单与磁盘。默认查哈希（有 mtime 缓存，第二次起很快）。"""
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
            continue
        if check_hash and f.get("sha256"):
            if cached_sha256(path) != f["sha256"]:
                problems.append(f"{os.path.basename(path)} sha256 不符")
    _check_runtime(manifest["runtime"], problems)

    dec = manifest["decision"]
    if not os.path.exists(dec.get("python", "")):
        problems.append("缺少 Laya 运行环境（venv python）")
    ddir = dec.get("local_dir", "")
    if not os.path.isdir(ddir):
        problems.append("缺少 Laya 本地权重目录")
    for f in dec.get("files", []):
        path = f.get("path") or ""
        if not path or not os.path.exists(path):
            problems.append(f"缺少 Laya 权重 {os.path.basename(path)}")
            continue
        if f.get("size") and os.path.getsize(path) != f["size"]:
            problems.append(f"{os.path.basename(path)} 大小不符")
            continue
        if check_hash and f.get("sha256") and cached_sha256(path) != f["sha256"]:
            problems.append(f"{os.path.basename(path)} sha256 不符")
    return {"ok": not problems, "problems": problems}


class LocalGen:
    """llama.cpp server 的生命周期与一次生成。"""

    def __init__(self, manifest: dict, *, port: int = 8731, ngl: int | None = None,
                 ctx: int | None = None):
        self.manifest = manifest
        self.m = manifest["generation"]
        self.rt = manifest["runtime"]
        self.templates = manifest["templates"]
        self.port = port
        self.ngl = self.m.get("ngl", 99) if ngl is None else ngl
        self.ctx = ctx or self.m.get("ctx", 4096)
        self.proc: subprocess.Popen | None = None
        self.reused = False
        self._verified = False
        self._verified_stat: tuple | None = None
        self.log_path = os.path.expanduser(
            f"~/.local/share/karen/logs/localgen-{port}.log")

    # ------------------------------------------------------------ lifecycle
    def _props(self) -> dict | None:
        """读取端口上服务的 /props；不是 llama-server 或字段异常返回 None。"""
        import urllib.request
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/props", timeout=2) as r:
                d = json.loads(r.read(200000).decode("utf-8", "ignore"))
        except Exception:                            # noqa: BLE001
            return None
        if not isinstance(d, dict):
            return None
        model = d.get("model_path") or d.get("model")
        if isinstance(model, list):
            model = model[0] if model else ""
        if not isinstance(model, str) or not model:
            return None
        d["_model"] = model
        return d

    def _health(self) -> bool:
        import urllib.request
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/health", timeout=2) as r:
                d = json.loads(r.read(2000).decode("utf-8", "ignore"))
            return isinstance(d, dict) and d.get("status") == "ok"
        except Exception:                            # noqa: BLE001
            return False

    def _stat_fingerprint(self) -> tuple:
        rows = []
        for f in self.m.get("files") or []:
            p = f.get("path") or ""
            try:
                st = os.stat(p)
                rows.append((p, st.st_size, st.st_mtime_ns))
            except OSError:
                rows.append((p, None, None))
        return tuple(rows)

    def _ensure_verified(self) -> None:
        """首次附着必须实算清单；同一对象后续只做 stat 缓存，不变不重复哈希。"""
        stat = self._stat_fingerprint()
        if self._verified and self._verified_stat == stat:
            return
        v = verify(self.manifest, check_hash=True)
        if not v["ok"]:
            raise LocalUnavailable("模型清单校验失败：" + "；".join(v["problems"]))
        self._verified = True
        self._verified_stat = stat

    def _port_open(self) -> bool:
        import socket
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.4):
                return True
        except OSError:
            return False

    def _terminate_own(self) -> None:
        p = self.proc
        self.proc = None
        if not p or p.poll() is not None:
            return
        p.terminate()
        try:
            p.wait(8)
        except subprocess.TimeoutExpired:
            p.kill()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                pass

    def _identity_ok(self, props: dict | None) -> bool:
        if not props:
            return False
        want = os.path.realpath(self.m["files"][0]["path"])
        got = props.get("_model") or ""
        if isinstance(got, list):
            got = got[0] if got else ""
        return os.path.realpath(str(got)) == want

    def start(self, timeout: float = 120.0) -> dict:
        if self.proc and self.proc.poll() is None:
            return {"started": True, "pid": self.proc.pid}
        # 首次附着（含复用）先过清单校验；同一对象后续不重复哈希
        self._ensure_verified()
        # 端口已有服务：只复用身份/模型路径匹配且健康的；否则拒绝，不杀它
        props = self._props()
        if props is not None:
            if self._identity_ok(props):
                if not self._health():
                    raise LocalUnavailable("端口上的同模型服务还在加载（/health 未就绪）")
                self.reused = True
                return {"started": True, "reused": True,
                        "pid": None, "model": props.get("_model")}
            raise LocalUnavailable(
                f"端口 {self.port} 已被其他模型占用（{props.get('_model')}），拒绝复用也不会杀掉它")
        if self._port_open():
            raise LocalUnavailable(
                f"端口 {self.port} 有服务但 /props 无法识别，拒绝当作自己的模型；不终止该进程")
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
        while time.time() < deadline:
            if self.proc.poll() is not None:
                self._terminate_own()
                raise LocalUnavailable(f"llama-server 退出：{self.log_path}")
            props = self._props()
            if props is not None:
                if self._identity_ok(props) and self._health():
                    return {"started": True, "pid": self.proc.pid,
                            "model": props.get("_model"), "seconds":
                            round(timeout - (deadline - time.time()), 1)}
                self._terminate_own()          # 端口被别的服务占了，收回自己的子进程
                raise LocalUnavailable(
                    f"端口 {self.port} 上有其他模型（{props.get('_model')}），"
                    "拒绝复用，也不杀那个进程")
            time.sleep(min(1.0, max(0.1, deadline - time.time())))
        self._terminate_own()
        raise LocalUnavailable(f"llama-server 未在 {timeout}s 内就绪：{self.log_path}")

    def stop(self) -> None:
        self._terminate_own()
        self.reused = False

    def alive(self) -> bool:
        if self.reused:
            props = self._props()
            return self._identity_ok(props) and self._health()
        return bool(self.proc and self.proc.poll() is None)

    # ------------------------------------------------------------ generate
    def chat_prompt(self, system: str, user: str) -> str:
        t = self.templates["chat"]
        return t.format(system=system.strip(), user=user.strip())

    def generate(self, system: str, user: str, *, max_tokens: int = 256,
                 temperature: float = 0.7, deadline_s: float = 60.0) -> dict:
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
        deadline = t0 + deadline_s            # 总期限：模型不可用就明确失败，不无限重试
        while time.time() < deadline:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            try:
                with urllib.request.urlopen(req, timeout=min(30.0, max(0.5, remaining))) as r:   # noqa: S310
                    data = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code != 503:
                    raise LocalUnavailable(f"本地模型请求失败 HTTP {e.code}") from e
                last = e
                time.sleep(min(1.0, max(0.1, deadline - time.time())))
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = e
                if time.time() >= deadline:
                    break
                time.sleep(min(1.0, max(0.1, deadline - time.time())))
        else:
            last = last or "deadline"
        if "data" not in locals():
            raise LocalUnavailable(
                f"本地模型在 {deadline_s:g}s 总期限内不可用（{last}）；可稍后 retry 或查看 "
                f"{self.log_path}")
        return {"text": (data.get("content") or "").strip(),
                "tokens": data.get("tokens_predicted"),
                "seconds": round(time.time() - t0, 2)}


class Laya:
    """Laya 决策模型，通过独立 venv 的桥进程调用（不占本进程的依赖）。"""

    def __init__(self, manifest: dict):
        self.d = manifest["decision"]
        self.bridge = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), "tools", "laya_bridge.py")

    def _files(self) -> list[dict]:
        return self.d.get("files") or []

    def available(self) -> tuple[bool, str]:
        if not os.path.exists(self.d.get("python", "")):
            return False, "Laya venv 不存在"
        if not os.path.exists(self.bridge):
            return False, "缺少 laya_bridge.py"
        try:
            out = subprocess.run([self.d["python"], self.bridge, "--probe"],
                                 input=json.dumps({"files": self._files()}),
                                 capture_output=True, text=True, timeout=180)
            obj = json.loads(out.stdout or "{}")
            if not obj.get("ok"):
                probs = obj.get("problems") or []
                return False, obj.get("reason") or ("权重校验失败：" + str(probs[:2]))
            return True, ""
        except Exception as e:                    # noqa: BLE001
            return False, f"{type(e).__name__}"

    def decide(self, state: str, question: dict, *, timeout: float = 60) -> dict:
        """question: {"type":"choice","criteria":{...}} 或 {"type":"noul",...}。"""
        payload = json.dumps({"local_dir": self.d.get("local_dir"),
                              "files": self._files(), "state": state,
                              "question": question}, ensure_ascii=False)
        out = subprocess.run([self.d["python"], self.bridge],
                             input=payload, capture_output=True, text=True,
                             timeout=timeout)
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
