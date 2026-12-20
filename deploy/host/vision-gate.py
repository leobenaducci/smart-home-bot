#!/usr/bin/env python3
"""The house's vision model, on the Studio's card only while somebody needs it.

A picture arrives (Alfred's describe_image, the camera reviewer, the WhatsApp
scout, the Studio's explainer); this gate reserves the card from the Studio --
asking for it *now*, which stops a Studio job and queues it again (household
decision, 2026-12-19: a picture does not wait 25 minutes behind a video) --
starts its own `ollama serve` on that card, and forwards the request. Requests
keep it up; IDLE_S without one and the server is stopped, which frees every
byte it held, and the reservation is given back.

It speaks Ollama on PORT, so a consumer names it like any other of the
household's Ollama servers (`ollama-vision:<model>`, cloud.ollama.instances
with `managed: false`). A read -- the model list, the version, what is
loaded, a model's details -- neither takes the card nor keeps it: the gate's
server answers while it is up, and the household's main Ollama, which shares
the same model store, while it is not. A probe cannot keep the Studio waiting.

Settings come from vision-gate.env, written by the deployer from
`cloud.vision_gate`. Stdlib only: it runs on the host.

  vision-gate.py run      serve (the unit's main process)
"""
from __future__ import annotations

import http.client
import http.server
import json
import os
import signal
import socketserver
import ssl
import subprocess
import sys
import threading
import time
import urllib.request

ENV = os.environ
PORT = int(ENV.get("PORT", "11435"))
LISTEN = ENV.get("LISTEN", "0.0.0.0")
BACKEND_PORT = int(ENV.get("BACKEND_PORT", "11439"))
GPU = ENV.get("GPU", "0")
MODEL = ENV.get("MODEL", "")
CONTEXT = ENV.get("CONTEXT", "16384")
KV = ENV.get("KV", "q8_0")
# Two when the camera reviewer has a model of its own here (deploy.py's
# vision_gate()): chat pictures and clip reviews then keep both loaded.
MAX_MODELS = ENV.get("MAX_MODELS", "1")
MODELS_DIR = ENV.get("MODELS_DIR", "/usr/share/ollama/.ollama/models")
OLLAMA_BIN = ENV.get("OLLAMA_BIN", "/usr/local/bin/ollama")
MAIN_URL = ENV.get("MAIN_URL", "http://127.0.0.1:11434")
IDLE_S = float(ENV.get("IDLE_S", "300"))
STUDIO_URL = ENV.get("STUDIO_URL", "").rstrip("/")
STUDIO_SECRET = ENV.get("STUDIO_SECRET", "")
HOLDER = ENV.get("HOLDER", "Vision")
# How long the server may take to answer after it starts.
START_S = float(ENV.get("START_S", "60"))
# How long a request may wait for the card before it is answered 503.
GRANT_S = float(ENV.get("GRANT_S", "600"))

# Requests that only read: never a reason to take the card, nor to keep it.
# Answered by the gate's server while it is up -- without counting as use, so
# the admin page's model probes (/api/tags about once a minute, /api/ps and
# /api/show for the VRAM figures) cannot hold the Studio's card forever --
# and otherwise by the main server, which reads the same model store, or by
# the gate itself.
READ_ONLY = {("GET", "/api/version"), ("GET", "/api/tags"), ("GET", "/v1/models"),
             ("GET", "/"), ("HEAD", "/"), ("GET", "/api/ps"), ("POST", "/api/show")}

_ctx = ssl.create_default_context()
_ctx.check_hostname = False
_ctx.verify_mode = ssl.CERT_NONE


def log(msg: str) -> None:
    print(f"vision-gate: {msg}", file=sys.stderr, flush=True)


def studio(method: str, path: str, body: dict | None = None, timeout: float = 75):
    """(status, json) from the Studio's reservation API, or (0, {}) unreachable."""
    if not (STUDIO_URL and STUDIO_SECRET):
        return 0, {}
    req = urllib.request.Request(
        STUDIO_URL + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Studio-Secret": STUDIO_SECRET, "X-Studio-User": "vision",
                 "X-Studio-Name": HOLDER, "X-Studio-Admin": "1",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ctx) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (OSError, ValueError):
        return 0, {}


class Card:
    """The reservation and the server on the card: up, or down. One lock: a
    burst of pictures reserves once and starts one server."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.rid = ""
        self.last = 0.0
        self.busy = 0                     # requests in flight

    # --- the reservation -------------------------------------------------
    def _reserve(self) -> bool:
        """Ask for the card now and wait for it. False: no Studio to ask (the
        card is then used as it is) or it was not granted in time."""
        if not (STUDIO_URL and STUDIO_SECRET):
            return True
        code, r = studio("POST", "/api/gpu/reservations",
                         {"holder": HOLDER, "purpose": "pictures for the house's vision model",
                          "minutes": max(5, int(IDLE_S // 60) + 5), "now": True, "wait": 55})
        if code == 0:
            log("the Studio did not answer; using the card without a reservation")
            return True
        self.rid = str(r.get("id") or "")
        if not self.rid:
            log(f"the Studio refused the reservation ({code}): {r}")
            return False
        if r.get("stopped"):
            log(f"the Studio's job {r['stopped']} was stopped for a picture; it is queued again")
        deadline = time.time() + GRANT_S
        while r.get("state") != "granted":
            if time.time() > deadline:
                log("the card was not granted in time")
                self._release()
                return False
            code, r = studio("GET", f"/api/gpu/reservations/{self.rid}?wait=55")
            if code == 404:
                log("the reservation ended before its turn")
                self.rid = ""
                return False
        return True

    def _release(self) -> None:
        if self.rid:
            studio("DELETE", f"/api/gpu/reservations/{self.rid}", timeout=15)
            self.rid = ""

    # --- the server --------------------------------------------------------
    def _alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _start(self) -> bool:
        env = {**ENV,
               "OLLAMA_HOST": f"127.0.0.1:{BACKEND_PORT}",
               "OLLAMA_MODELS": MODELS_DIR,
               "OLLAMA_NOPRUNE": "1",
               "OLLAMA_CONTEXT_LENGTH": CONTEXT,
               "OLLAMA_KV_CACHE_TYPE": KV,
               "OLLAMA_FLASH_ATTENTION": "1",
               "OLLAMA_NUM_PARALLEL": "1",
               "OLLAMA_MAX_LOADED_MODELS": MAX_MODELS,
               # Loaded until the gate stops the server: the gate decides idle.
               "OLLAMA_KEEP_ALIVE": "-1",
               "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
               "CUDA_VISIBLE_DEVICES": GPU}
        self.proc = subprocess.Popen([OLLAMA_BIN, "serve"], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + START_S
        while time.time() < deadline:
            if self.proc.poll() is not None:
                log(f"ollama serve exited at start ({self.proc.returncode})")
                return False
            try:
                c = http.client.HTTPConnection("127.0.0.1", BACKEND_PORT, timeout=2)
                c.request("GET", "/api/version")
                if c.getresponse().status == 200:
                    return True
            except OSError:
                pass
            time.sleep(0.5)
        log("ollama serve did not answer in time")
        self._stop()
        return False

    def _stop(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
            self.proc = None

    # --- what a request does ----------------------------------------------
    def acquire(self) -> bool:
        with self.lock:
            self.last = time.time()
            if self._alive():
                self.busy += 1
                return True
            self._stop()
            t0 = time.time()
            log("a picture: asking for the card")
            if not self._reserve():
                return False
            t1 = time.time()
            if not self._start():
                self._release()
                return False
            log(f"up on card {GPU}" + (f" (reservation {self.rid})" if self.rid else "")
                + f": card in {t1 - t0:.0f} s, server in {time.time() - t1:.0f} s")
            self.busy += 1
            return True

    def done(self) -> None:
        with self.lock:
            self.busy = max(0, self.busy - 1)
            self.last = time.time()

    def tick(self) -> None:
        """Every few seconds: idle long enough, down; and a heartbeat."""
        with self.lock:
            if self.proc is None:
                return
            if not self._alive():
                log("ollama serve died; the card goes back")
                self.proc = None
                self._release()
                return
            if self.busy == 0 and time.time() - self.last > IDLE_S:
                self._stop()
                self._release()
                log(f"idle {int(IDLE_S)} s: stopped, the card is the Studio's again")

    def heartbeat(self) -> None:
        with self.lock:
            rid = self.rid
        if rid:
            code, _ = studio("POST", f"/api/gpu/reservations/{rid}/heartbeat", {})
            if code == 404:
                log("the reservation is gone; the Studio may take the card back")

    def shutdown(self) -> None:
        with self.lock:
            self._stop()
            self._release()


CARD = Card()
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
       "trailers", "transfer-encoding", "upgrade", "host", "content-length"}


def _only_model(payload: bytes, path: str) -> bytes:
    """The main server's model list, cut down to this gate's model."""
    try:
        data = json.loads(payload)
    except ValueError:
        return payload
    if path == "/api/tags" and MODEL:
        data["models"] = [m for m in data.get("models", []) if m.get("name") == MODEL
                          or m.get("model") == MODEL]
    elif path == "/v1/models" and MODEL:
        data["data"] = [m for m in data.get("data", []) if m.get("id") == MODEL]
    return json.dumps(data).encode()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):            # quiet: one line per start/stop is enough
        pass

    def _forward(self) -> None:
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        if (self.command, path) in READ_ONLY:
            return self._read_only(path, body)
        if not CARD.acquire():
            return self._reply(503, b'{"error":"the vision model could not get the card; try again"}')
        try:
            self._relay(f"http://127.0.0.1:{BACKEND_PORT}", path, body)
        finally:
            CARD.done()

    def _read_only(self, path: str, body: bytes | None) -> None:
        """A read, answered without reserving the card or resetting its idle
        clock: the gate's server when it is up, else what is true without it."""
        if CARD._alive():
            got = self._fetch(f"http://127.0.0.1:{BACKEND_PORT}", body)
            if got is not None:
                return self._reply(got[0], _only_model(got[1], path), got[2])
        if path == "/api/version":
            return self._reply(200, b'{"version":"vision-gate"}')
        if path == "/api/ps":
            return self._reply(200, b'{"models":[]}')           # nothing is loaded
        got = self._fetch(MAIN_URL, body)
        if got is None:
            return self._reply(502, b'{"error":"vision model unreachable"}')
        self._reply(got[0], _only_model(got[1], path), got[2])

    def _fetch(self, base: str, body: bytes | None):
        """(status, body, content type) of this request at `base`, or None."""
        h, _, p = base.split("://", 1)[1].partition(":")
        conn = http.client.HTTPConnection(h, int(p or 80), timeout=30)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            r = conn.getresponse()
            return r.status, r.read(), r.getheader("Content-Type") or "application/json"
        except OSError:
            return None
        finally:
            conn.close()

    def _relay(self, base: str, path: str, body: bytes | None) -> None:
        host = base.split("://", 1)[1]
        h, _, p = host.partition(":")
        conn = http.client.HTTPConnection(h, int(p or 80), timeout=600)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            r = conn.getresponse()
        except OSError as e:
            return self._reply(502, json.dumps({"error": f"vision model unreachable: {e}"}).encode())
        # Streamed through as it comes: a chat answer arrives in pieces.
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        while True:
            chunk = r.read1(65536) if hasattr(r, "read1") else r.read(65536)
            if not chunk:
                break
            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")

    def _reply(self, status: int, data: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_GET = do_POST = do_DELETE = do_HEAD = _forward


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _ticker() -> None:
    n = 0
    while True:
        time.sleep(5)
        CARD.tick()
        n += 1
        if n % 120 == 0:                          # every ten minutes
            CARD.heartbeat()


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] != "run":
        print(__doc__)
        return 2
    srv = Server((LISTEN, PORT), Handler)

    def _bye(*_):
        CARD.shutdown()
        os._exit(0)

    signal.signal(signal.SIGTERM, _bye)
    signal.signal(signal.SIGINT, _bye)
    threading.Thread(target=_ticker, daemon=True).start()
    log(f"listening on {LISTEN}:{PORT} for {MODEL or 'any model'} on card {GPU}; "
        f"idle {int(IDLE_S)} s gives the card back")
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
