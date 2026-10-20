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


def serve(model_path):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):                        # noqa: N802
            body = (json.dumps({"status": "ok"}) if self.path == "/health"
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
    localstack.verify = lambda *a, **k: {"ok": True}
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
    srv.shutdown()

    srv2 = serve("/tmp/other-model.gguf")
    g2 = localstack.LocalGen(manifest(model), port=srv2.server_address[1])
    try:
        g2.start()
        check("错误模型被拒绝", False, "未抛错")
    except localstack.LocalUnavailable as e:
        check("错误模型被拒绝且不 spawn", "其他模型" in str(e) and spawned == [], str(e)[:40])
    srv2.shutdown()
    print(f"\n{PASS}/{PASS + FAIL} passed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
