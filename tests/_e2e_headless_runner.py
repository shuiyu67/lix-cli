"""真子进程端到端验证：模拟 Harbor 的 `</dev/null` 调用方式。

用法：python tests/_e2e_headless_runner.py
起一个假 OpenAI 端点，用 subprocess + stdin=DEVNULL 跑 ai_cli.py，
覆盖 --prompt 与 INSTRUCTION_FILE 两种入口，校验退出码与文件落盘。
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _text(text):
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}


def _fc(calls):
    return {"choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": cid, "type": "function",
                        "function": {"name": n, "arguments": json.dumps(a)}} for cid, n, a in calls],
    }, "finish_reason": "tool_calls"}]}


class Server:
    def __init__(self, script):
        self.script = list(script)
        self.count = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                i = outer.count
                outer.count += 1
                body = outer.script[min(i, len(outer.script) - 1)]
                data = json.dumps(body, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def run(args, env, timeout=120):
    p = subprocess.run([sys.executable, os.path.join(ROOT, "ai_cli.py"), *args],
                       cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout)
    return p


def main():
    tmp = tempfile.mkdtemp(prefix="lix_e2e_")
    target = os.path.join(tmp, "out.txt")
    cfg = os.path.join(tmp, "config.json")
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"api": {"engines": {}}, "system": {}, "plugins": {}}, f)

    srv = Server([
        _fc([("c1", "file_manager", {"operation": "write", "path": target, "content": "hello-e2e"})]),
        _text("已完成写入。"),
    ])
    base_env = dict(os.environ)
    base_env.update({
        "LIX_CONFIG_FILE": cfg,
        "LIX_DATA_DIR": os.path.join(tmp, "data"),
        "LIX_BASE_URL": f"http://127.0.0.1:{srv.port}/v1",
        "LIX_API_KEY": "sk-e2e",
        "LIX_MODEL": "e2e-model",
        "NO_PROXY": "127.0.0.1,localhost",
    })
    ok = True
    try:
        # ① --prompt + --safe off
        p = run(["--prompt", "写 out.txt", "--safe", "off"], base_env)
        print("[1] exit", p.returncode, "| file:", open(target, encoding="utf-8").read() if os.path.exists(target) else "MISSING")
        print("    stdout:", p.stdout.strip().splitlines()[-3:])
        print("    stderr:", p.stderr.strip().splitlines()[-3:])
        if p.returncode != 0 or not os.path.exists(target):
            ok = False

        # ② INSTRUCTION_FILE（Harbor 注入）
        if os.path.exists(target):
            os.remove(target)
        instr = os.path.join(tmp, "instruction.txt")
        with open(instr, "w", encoding="utf-8") as f:
            f.write("写 out.txt")
        env2 = dict(base_env)
        env2["INSTRUCTION_FILE"] = instr
        env2.pop("LIX_HEADLESS", None)
        p = run(["--safe", "off"], env2)
        print("[2] exit", p.returncode, "| stdout tail:", p.stdout.strip().splitlines()[-2:])
        print("    stderr tail:", p.stderr.strip().splitlines()[-2:])
        if p.returncode != 0:
            ok = False

        # ③ 非交互 + normal：写被拒但进程正常结束
        if os.path.exists(target):
            os.remove(target)
        p = run(["--prompt", "写 out.txt"] + [], base_env)
        print("[3] exit", p.returncode, "| file exists:", os.path.exists(target))
        if p.returncode != 0 or os.path.exists(target):
            ok = False

        # ④ 失败：端点不可达 → 退出码 1
        env4 = dict(base_env)
        env4["LIX_BASE_URL"] = "http://127.0.0.1:1/v1"
        p = run(["--prompt", "hi", "--safe", "off"], env4, timeout=90)
        print("[4] exit", p.returncode, "| stderr:", p.stderr.strip().splitlines()[-1:] )
        if p.returncode != 1:
            ok = False
    finally:
        srv.close()

    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
