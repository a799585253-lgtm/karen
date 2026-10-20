"""LocalGen 生命周期：复用正确服务、拒绝错误服务、不重复 spawn。"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
from karen import localstack  # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS  {name}  {detail}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {detail}")


def manifest(model_path):
    return {"generation": {"files": [{"path": model_path}], "ngl": 0, "ctx": 1024},
            "runtime": {"binary": "/bin/false", "lib_dir": "/tmp"},
            "templates": {"chat": "{system}\\n{user}", "stop": []}, "decision": {}}


def serve(model_path, health=None):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):                        # noqa: N802
            body = (json.dumps(health if health is not None else {"status": "ok"})
                    if self.path == "/health"
                    else json.dumps({"model_path": model_path})).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    calls = {"n": 0}
    localstack.verify = lambda *a, **k: (calls.__setitem__("n", calls["n"] + 1),
                                         {"ok": True})[1]
    spawned = []
    localstack.subprocess.Popen = lambda *a, **k: spawned.append(a) or (_ for _ in ()).throw(
        AssertionError("不应 spawn"))
    model = "/tmp/karen-test-model.gguf"
    srv = serve(model)
    port = srv.server_address[1]
    g = localstack.LocalGen(manifest(model), port=port)
    r = g.start()
    check("复用同模型服务且不 spawn",
          r.get("reused") is True and spawned == [], str(r))
    check("首次复用也实际校验清单", calls["n"] == 1, str(calls))
    g.start()
    check("同一对象复用不重复哈希", calls["n"] == 1, str(calls))
    srv.shutdown()

    srv2 = serve("/tmp/other-model.gguf")
    g2 = localstack.LocalGen(manifest(model), port=srv2.server_address[1])
    try:
        g2.start()
        check("错误模型被拒绝", False, "未抛错")
    except localstack.LocalUnavailable as e:
        check("错误模型被拒绝且不 spawn", "其他模型" in str(e) and spawned == [], str(e)[:40])
    srv2.shutdown()

    srv3 = serve(model)
    g3 = localstack.LocalGen(manifest(model), port=srv3.server_address[1])
    localstack.verify = lambda *a, **k: (calls.__setitem__("n", calls["n"] + 1),
                                         {"ok": False, "problems": ["synthetic hash mismatch"]})[1]
    try:
        g3.start()
        check("首次校验失败即拒", False, "未抛错")
    except localstack.LocalUnavailable as e:
        check("首次校验失败即拒", "校验失败" in str(e), str(e)[:40])
    srv3.shutdown()

    srv4 = serve(model)
    g4 = localstack.LocalGen(manifest(model), port=srv4.server_address[1])
    g4._props = lambda: {"_model": "/tmp/changed-model.gguf"}
    g4._health = lambda: True
    g4._verified = True
    g4._verified_stat = g4._stat_fingerprint()
    try:
        g4.start()
        check("身份变化拒绝", False, "未抛错")
    except localstack.LocalUnavailable as e:
        check("身份变化拒绝", "其他模型" in str(e), str(e)[:40])
    srv4.shutdown()

    srv5 = serve(model, health={})
    g5 = localstack.LocalGen(manifest(model), port=srv5.server_address[1])
    localstack.verify = lambda *a, **k: {"ok": True}
    check("空 /health 不算就绪", g5._health() is False, str(g5._health()))
    try:
        g5.start()
        check("加载中不就绪即拒", False, "未抛错")
    except localstack.LocalUnavailable as e:
        check("加载中不就绪即拒", "还在加载" in str(e), str(e)[:40])
    srv5.shutdown()

    class FP:
        def __init__(self):
            self.terminated = self.waited = self.killed = False
        def poll(self):
            return None
        def terminate(self):
            self.terminated = True
        def wait(self, timeout=None):
            self.waited = True
            return 0
        def kill(self):
            self.killed = True

    fp = FP()
    g6 = localstack.LocalGen(manifest(model), port=45999)
    localstack.verify = lambda *a, **k: {"ok": True}
    localstack.subprocess.Popen = lambda *a, **k: fp
    g6._props = lambda: None
    g6._port_open = lambda: False
    try:
        g6.start(timeout=0.2)
        check("启动超时清理自有进程", False, "未抛错")
    except localstack.LocalUnavailable as e:
        check("启动超时清理自有进程", fp.terminated and fp.waited and "未在" in str(e),
              f"term={fp.terminated} wait={fp.waited}")

    import time as _t
    class S503(BaseHTTPRequestHandler):
        def do_POST(self):                       # noqa: N802
            self.send_response(503)
            self.end_headers()
        def log_message(self, *a):
            pass
    srv6 = ThreadingHTTPServer(("127.0.0.1", 0), S503)
    threading.Thread(target=srv6.serve_forever, daemon=True).start()
    g7 = localstack.LocalGen(manifest(model), port=srv6.server_address[1])
    g7.alive = lambda: True
    t0 = _t.time()
    try:
        g7.generate("s", "u", deadline_s=0.4)
        check("503 总期限有界", False, "未抛错")
    except localstack.LocalUnavailable as e:
        elapsed = _t.time() - t0
        check("503 总期限有界", elapsed < 2.0 and "0.4s" in str(e), f"{elapsed:.2f}s")
    srv6.shutdown()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
