#!/usr/bin/env python3
"""The vision gate's card, end to end against a fake Ollama: a read never
takes the card and never keeps it; a picture does both.

Runs deploy/host/vision-gate.py as the unit does, with OLLAMA_BIN pointed at a
stand-in server and no Studio (the card is then used without a reservation).
Takes about twenty seconds: the gate checks for idleness every five."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
failures: list[str] = []


def check(name: str, ok: bool, detail="") -> None:
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"  <- {detail}"))
    if not ok:
        failures.append(name)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# The household's main Ollama: says who answered, and counts what it got.
MAIN_SEEN: list[str] = []


class Main(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _answer(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        MAIN_SEEN.append(f"{self.command} {self.path}")
        body = json.dumps({"from": "main", "models": [{"name": "vl"}, {"name": "other"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_POST = do_HEAD = _answer


# The gate's own `ollama serve`: a script that answers on OLLAMA_HOST.
FAKE_OLLAMA = '''#!/usr/bin/env python3
import json, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
host, port = os.environ["OLLAMA_HOST"].split(":")
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _a(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n: self.rfile.read(n)
        body = json.dumps({"from": "backend", "models": [{"name": "vl"}],
                           "message": {"content": "a cat"}}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    do_GET = do_POST = _a
ThreadingHTTPServer((host, int(port)), H).serve_forever()
'''


def ask(port: int, method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def main() -> int:
    main_port, gate_port, backend_port = free_port(), free_port(), free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", main_port), Main)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:
        fake = Path(tmp) / "ollama"
        fake.write_text(FAKE_OLLAMA)
        fake.chmod(0o755)
        env = {"PATH": os.environ.get("PATH", ""), "PORT": str(gate_port), "LISTEN": "127.0.0.1",
               "BACKEND_PORT": str(backend_port), "MODEL": "vl", "OLLAMA_BIN": str(fake),
               "MAIN_URL": f"http://127.0.0.1:{main_port}", "IDLE_S": "3", "MODELS_DIR": tmp,
               "STUDIO_URL": "", "STUDIO_SECRET": ""}
        gate = subprocess.Popen([sys.executable, "-I", str(ROOT / "deploy/host/vision-gate.py"), "run"],
                                env=env, stderr=subprocess.PIPE, text=True)
        try:
            for _ in range(50):
                try:
                    ask(gate_port, "GET", "/api/version")
                    break
                except OSError:
                    time.sleep(0.1)

            print("\nreads, with nothing on the card")
            tags = ask(gate_port, "GET", "/api/tags")
            check("the model list comes from the main server, cut to the gate's model",
                  tags.get("from") == "main" and [m["name"] for m in tags["models"]] == ["vl"], tags)
            check("a model's details come from the main server",
                  ask(gate_port, "POST", "/api/show", {"model": "vl"}).get("from") == "main")
            check("what is loaded is nothing", ask(gate_port, "GET", "/api/ps") == {"models": []})
            req = urllib.request.Request(f"http://127.0.0.1:{gate_port}/", method="HEAD")
            with urllib.request.urlopen(req, timeout=10) as r:
                check("a HEAD health check answers", r.status == 200, r.status)
            check("and none of them started the server",
                  ask(gate_port, "GET", "/api/ps") == {"models": []})

            print("\na picture")
            check("is answered by the gate's server",
                  ask(gate_port, "POST", "/api/chat", {"model": "vl"}).get("from") == "backend")
            check("which then answers the reads, without the main server",
                  ask(gate_port, "GET", "/api/ps").get("from") == "backend"
                  and ask(gate_port, "POST", "/api/show", {"model": "vl"}).get("from") == "backend")

            print("\nprobes do not keep the card")
            deadline = time.time() + 15
            stopped = False
            while time.time() < deadline:
                ask(gate_port, "GET", "/api/tags")       # the admin page, once a minute, faster
                if ask(gate_port, "GET", "/api/ps") == {"models": []}:
                    stopped = True
                    break
                time.sleep(0.5)
            check("probing every half second, the server still stops when idle", stopped)
        finally:
            gate.terminate()
            try:
                _, err = gate.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                gate.kill()
                _, err = gate.communicate()
            srv.shutdown()
    check("the gate logged its idle stop", "idle 3 s: stopped" in err, err[-400:])
    print(f"\n{len(failures)} FAILED: {failures}" if failures else "\nall passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
