#!/usr/bin/env python3
"""omp-serve: the Programmer's local-model turns, on oh-my-pi, for one member.

omp is a CLI that speaks JSON lines on stdio (`omp --mode rpc`); the portal is
a container that speaks HTTP. This sits between them, on the host, as the user
who runs the household's `opencode serve` -- the same account, the same
loopback-only boundary, the same per-member split (one MCP token each, so one
server each).

One omp process per conversation key, started on that key's first prompt and
stopped after OMP_IDLE_SECONDS without one (and all of them with the unit). Each key has its own session
directory, so a key that comes back after its process was stopped resumes with
`--continue` and the model still has the conversation.

Why omp and not OpenCode for these turns (2026-11-28): with Strata Coder,
OpenCode got tool calls back written out as text, mixed languages, and ended a
checkout in markup; omp at the same window, thinking off, ran the same model
cleanly. Go turns stay on OpenCode -- see docs/opencode-programmer.md.

API (basic auth, user `omp`, password OMP_SERVE_PASSWORD):
  POST /v1/turn   {key, text, [model]} -> NDJSON, one normalised frame a line, ending
                                  with {"type": "end", "status": ...}
  POST /v1/abort  {key, [fresh_next]} -> {"ok": bool}; with fresh_next the
                                  conversation's next turn starts a new session
  GET  /v1/last?key=           -> {"text": str, "busy": bool}
  GET  /v1/health              -> {"healthy": true, "children": n}

Stdlib only, like programmer-local-lan-gate.py: it runs from the user's config
directory with the system python3.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("OMP_SERVE_PORT", "4196"))
PASSWORD = os.environ.get("OMP_SERVE_PASSWORD", "")
BIN = os.path.expanduser(os.environ.get("OMP_BIN", "~/.local/bin/omp"))
STATE = Path(os.path.expanduser(os.environ.get("OMP_SERVE_STATE", "~/.local/state/omp-serve")))
CWD = os.environ.get("OMP_SERVE_CWD", "")
MODEL = os.environ.get("OMP_MODEL", "")
# Other models a turn may name (`{"model": ...}`): the cloud model of the
# Programmer, run through omp too since Go was cancelled (2026-12-10). Only
# these and OMP_MODEL; anything else is refused, because the portal chooses the
# model and this is what stops a bad value reaching omp's command line.
EXTRA_MODELS = {m.strip() for m in os.environ.get("OMP_EXTRA_MODELS", "").split(",") if m.strip()}
# How hard a turn thinks: the deployer writes it from cloud.opencode.fallback.
# omp_thinking. Anything but a level Qwen4's template takes is off, never
# passed on -- the template errors on an unknown word mid-turn.
THINKING = os.environ.get("OMP_THINKING", "off").strip()
if THINKING not in ("off", "low", "high", "xhigh"):
    THINKING = "off"
# The cloud model's own level (cloud.opencode.cloud_thinking): Anthropic takes
# omp's whole range, and the local model's setting is tuned for Qwen4, not for
# it. Unset or unknown, a cloud turn uses THINKING, as before.
CLOUD_THINKING = os.environ.get("OMP_CLOUD_THINKING", "").strip()
if CLOUD_THINKING not in ("off", "minimal", "low", "medium", "high", "xhigh", "max"):
    CLOUD_THINKING = THINKING
PERSONA = os.environ.get("OMP_PERSONA", "")
GUARD = os.path.expanduser(os.environ.get("OMP_GUARD", ""))
TOOLS = os.environ.get("OMP_TOOLS", "read,bash,edit,write,grep,glob,todo")
IDLE = float(os.environ.get("OMP_IDLE_SECONDS", "1200"))
REAP_EVERY = float(os.environ.get("OMP_REAP_EVERY", "30"))
# A turn that produces no frame for this long is over, whatever omp thinks: the
# portal is waiting on the stream and has nothing else to go by.
SILENCE = float(os.environ.get("OMP_SILENCE_SECONDS", "900"))
# A tool still running is not silence: a build or a test run says nothing until
# it ends, and two were aborted at 15 minutes on 2026-11-29. Its own timeout
# bounds it; this bounds one whose timeout does not.
TOOL_CAP = float(os.environ.get("OMP_TOOL_CAP_SECONDS", "3600"))
# Tool results go to the portal as steps; it shows a few lines of each. The
# whole output stays in omp's session, where the model reads it.
RESULT_CAP = 20000

# What omp is given of this process's environment, and nothing else. The unit
# runs as a person: their environment has whatever their login put there.
_ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
             "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
             "PI_CODING_AGENT_DIR", "PROGRAMMER_LOCAL_API_KEY", "GUARD_CONFIG", "TMPDIR")


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def _own_group() -> None:
    """Each omp in a process group of its own, so stopping one stops the shell
    commands it started too.

    Not PR_SET_PDEATHSIG, as pi_runner.py uses: that fires when the *thread*
    that started the child exits, and these are started from a request thread
    that ends with the request -- measured, every omp was SIGTERMed the moment
    its first turn ended. Outliving this server is systemd's to prevent: the
    unit's default KillMode=control-group stops the whole cgroup with it.
    """
    os.setsid()


def _child_env() -> dict:
    # OMP_PASS_ENV names any others a project's notes rely on (comma-separated).
    keep = set(_ENV_KEEP) | {k.strip() for k in os.environ.get("OMP_PASS_ENV", "").split(",") if k.strip()}
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.pop("CLAUDE_CONFIG_DIR", None)   # would pull a person's Claude config in
    env["PATH"] = ":".join([os.path.expanduser("~/.local/bin"), env.get("PATH", "/usr/bin:/bin")])
    return env


def _key_dir(key: str) -> Path:
    return STATE / "sessions" / hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _text_of(result) -> str:
    """A tool result's text, whatever shape omp gave it."""
    if isinstance(result, dict):
        parts = result.get("content") or []
        if isinstance(parts, list):
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        return str(parts)
    return "" if result is None else str(result)


def normalise(frame: dict) -> dict | None:
    """omp's frame as the portal reads it, or None for one it does not need.

    The portal knows these names and nothing of omp's own, so a frame omp
    renames in a release is a change here and only here.
    """
    ty = frame.get("type")
    if ty == "message_update":
        ev = frame.get("assistantMessageEvent") or {}
        kind = ev.get("type")
        if kind == "text_delta" and ev.get("delta"):
            return {"type": "text", "delta": ev["delta"]}
        if kind == "thinking_delta" and ev.get("delta"):
            return {"type": "thinking", "delta": ev["delta"]}
        if kind == "error":
            err = ev.get("error") or {}
            return {"type": "error", "message": str(err.get("errorMessage") or err.get("message")
                                                    or ev.get("reason") or "the model failed")}
        return None
    if ty == "tool_execution_start":
        return {"type": "tool", "id": frame.get("toolCallId"), "name": frame.get("toolName"),
                "args": frame.get("args") or {}}
    if ty == "tool_execution_end":
        return {"type": "result", "id": frame.get("toolCallId"), "name": frame.get("toolName"),
                "error": bool(frame.get("isError")),
                "output": _text_of(frame.get("result"))[:RESULT_CAP]}
    if ty == "turn_end":
        # One model step ended. The portal draws the text of the next one apart.
        return {"type": "step"}
    if ty and ("compaction" in ty or ty in ("auto_retry_start", "auto_retry_end", "notice")):
        return {"type": "notice", "kind": ty,
                "message": str(frame.get("message") or frame.get("errorMessage") or "")[:400]}
    if ty == "prompt_result":
        return {"type": "end", "status": frame.get("status") or "completed"}
    if ty == "response" and frame.get("command") == "prompt" and frame.get("success") is False:
        return {"type": "end", "status": "error", "message": str(frame.get("error") or "")[:400]}
    return None


class Child:
    """One omp process, one conversation."""

    def __init__(self, key: str, model: str = ""):
        self.key = key
        self.model = model or MODEL
        self.dir = _key_dir(key)
        self.dir.mkdir(parents=True, exist_ok=True)
        resume = any(self.dir.glob("*.jsonl"))
        thinking = CLOUD_THINKING if self.model in EXTRA_MODELS else THINKING
        cmd = [BIN, "--mode", "rpc", "--no-title", "--no-skills", "--no-extensions", "--no-lsp",
               "--thinking", thinking, "--session-dir", str(self.dir), "--tools", TOOLS]
        if self.model:
            cmd += ["--model", self.model]
        if CWD:
            cmd += ["--cwd", CWD]
        if PERSONA:
            cmd += ["--append-system-prompt", PERSONA]
        if GUARD:
            cmd += ["-e", GUARD]
        if resume:
            cmd.append("--continue")
        (self.dir / "key").write_text(key, encoding="utf-8")
        self.err = self.dir / "omp.err"
        self.err_from = self.err.stat().st_size if self.err.exists() else 0
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=open(self.err, "ab"), cwd=CWD or None, env=_child_env(),
            text=True, bufsize=1, preexec_fn=_own_group)
        self.ready = threading.Event()
        self.lock = threading.Lock()          # one turn at a time
        self.wlock = threading.Lock()         # one writer on omp's stdin
        self.busy = False
        self.sink: queue.Queue | None = None  # the running turn's frames
        self.replies: dict[str, queue.Queue] = {}
        self.last_used = time.time()
        self.seq = 0
        self.tools: dict[str, float] = {}     # running tool call -> started at
        threading.Thread(target=self._read, daemon=True).start()
        log(f"omp started for {key[:40]} (pid {self.proc.pid}{', resumed' if resume else ''})")

    def alive(self) -> bool:
        return self.proc.poll() is None

    def fence_failed(self) -> str:
        """Why the guard is not running in this omp, or "".

        omp goes on without an extension it could not load -- measured
        2026-11-28: a guard path with an unexpanded `~` printed "Failed to load
        extension" and the turn then read ~/.bashrc. A fence that fails open is
        no fence, so this one is checked before every turn is let through.
        """
        if not GUARD:
            return ""
        try:
            with open(self.err, "rb") as f:
                f.seek(self.err_from)
                said = f.read().decode("utf-8", "replace")
        except OSError:
            return ""
        for line in said.splitlines():
            if "Failed to load extension" in line or "extension" in line.lower() and "error" in line.lower():
                return line.strip()[:300]
        return ""

    def _read(self) -> None:
        for line in self.proc.stdout:
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            ty = frame.get("type")
            if ty == "ready":
                self.ready.set()
                continue
            rid = str(frame.get("id") or "")
            if ty == "response" and rid in self.replies and frame.get("command") != "prompt":
                self.replies.pop(rid).put(frame)
                continue
            if ty == "tool_execution_start":
                self.tools[str(frame.get("toolCallId") or "")] = time.time()
            elif ty == "tool_execution_end":
                self.tools.pop(str(frame.get("toolCallId") or ""), None)
            elif ty == "agent_end":
                self.tools.clear()
            sink = self.sink
            if sink is not None:
                out = normalise(frame)
                if out is not None:
                    sink.put(out)
        code = self.proc.wait()
        log(f"omp for {self.key[:40]} exited ({code})")
        self.ready.set()
        if self.sink is not None:
            self.sink.put({"type": "end", "status": "error",
                           "message": f"omp exited ({code}) part way through"})

    def _write(self, cmd: dict, reply: queue.Queue | None = None) -> str:
        with self.wlock:
            self.seq += 1
            cmd["id"] = rid = f"s{self.seq}"
            if reply is not None:
                self.replies[rid] = reply
            self.proc.stdin.write(json.dumps(cmd) + "\n")
            self.proc.stdin.flush()
        return rid

    def send(self, cmd: dict) -> str:
        return self._write(cmd)

    def ask(self, cmd: dict, timeout: float = 10) -> dict:
        q: queue.Queue = queue.Queue()
        rid = self._write(cmd, q)
        try:
            return q.get(timeout=timeout)
        except queue.Empty:
            self.replies.pop(rid, None)
            return {}

    def stop(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass


children: dict[str, Child] = {}
children_lock = threading.Lock()


STALE = "start-fresh"  # marker: the next turn of this key starts a new session


def mark_stale(key: str) -> None:
    """The portal stopped this conversation's turn as stuck (a call repeated,
    going nowhere). Resuming that session hands the model the very loop it
    was stopped for: it resumed and ran the same grep on the next turn, twice
    (2026-12-01). On disk, so it holds across a restart of either side."""
    d = _key_dir(key)
    d.mkdir(parents=True, exist_ok=True)
    (d / STALE).write_text(str(int(time.time())), encoding="utf-8")


def retire_if_stale(key: str) -> bool:
    """Before a turn: a key marked stale has its process stopped and its
    session moved aside (kept, under stale/<when>/, for reading what went
    wrong), so omp starts without --continue. A busy process is left alone --
    the turn it is running decides nothing -- and the marker waits."""
    d = _key_dir(key)
    marker = d / STALE
    if not marker.exists():
        return False
    with children_lock:
        c = children.get(key)
        if c is not None and c.busy:
            return False
        if c is not None:
            children.pop(key, None)
            c.stop()
    aside = d / "stale" / time.strftime("%Y%m%d-%H%M%S")
    aside.mkdir(parents=True, exist_ok=True)
    for f in list(d.glob("*.jsonl")) + [p for p in d.iterdir() if p.is_dir() and p.name != "stale"]:
        f.rename(aside / f.name)
    marker.unlink()
    log(f"omp session for {key[:40]} set aside as stuck; the next turn starts fresh")
    return True


def child_for(key: str, start: bool = True, model: str = "") -> Child | None:
    with children_lock:
        c = children.get(key)
        if c is not None and not c.alive():
            children.pop(key, None)
            c = None
        if c is None and start:
            c = children[key] = Child(key, model)
        return c


def reaper() -> None:
    while True:
        time.sleep(REAP_EVERY)
        now = time.time()
        with children_lock:
            idle = [k for k, c in children.items() if not c.busy and now - c.last_used > IDLE]
            for k in idle:
                children.pop(k).stop()
                log(f"omp for {k[:40]} stopped after {int(IDLE)}s idle")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _authed(self) -> bool:
        if not PASSWORD:
            return False   # never serve a shell without one
        got = self.headers.get("Authorization", "")
        want = "Basic " + base64.b64encode(f"omp:{PASSWORD}".encode()).decode()
        return hmac.compare_digest(got.encode(), want.encode())

    def _json(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        try:
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/v1/health":
            with children_lock:
                n = sum(c.alive() for c in children.values())
            return self._json(200, {"healthy": os.access(BIN, os.X_OK), "children": n})
        if not self._authed():
            return self._json(401, {"error": "unauthorised"})
        if url.path == "/v1/last":
            key = (parse_qs(url.query).get("key") or [""])[0]
            c = child_for(key, start=False) if key else None
            if c is None:
                return self._json(200, {"text": "", "busy": False})
            reply = c.ask({"type": "get_last_assistant_text"})
            data = reply.get("data")
            text = data.get("text") if isinstance(data, dict) else data
            return self._json(200, {"text": str(text or ""), "busy": c.busy})
        return self._json(404, {"error": "no such route"})

    def do_POST(self):
        if not self._authed():
            return self._json(401, {"error": "unauthorised"})
        url = urlparse(self.path)
        body = self._body()
        key = str(body.get("key") or "")
        if not key:
            return self._json(400, {"error": "a key is required"})
        if url.path == "/v1/abort":
            if body.get("fresh_next"):
                mark_stale(key)
            c = child_for(key, start=False)
            if c is not None and c.busy:
                c.send({"type": "abort"})
                return self._json(200, {"ok": True})
            return self._json(200, {"ok": False})
        if url.path == "/v1/turn":
            model = str(body.get("model") or "").strip()
            if model and model != MODEL and model not in EXTRA_MODELS:
                return self._json(400, {"error": f"model {model!r} is not one this server runs"})
            return self._turn(key, str(body.get("text") or ""), model)
        return self._json(404, {"error": "no such route"})

    def _turn(self, key: str, text: str, model: str = "") -> None:
        if not text.strip():
            return self._json(400, {"error": "nothing to say"})
        try:
            retire_if_stale(key)
            c = child_for(key, model=model)
        except OSError as e:
            return self._json(503, {"error": f"omp would not start: {e}"})
        if not c.lock.acquire(blocking=False):
            return self._json(409, {"error": "this conversation already has a turn running"})
        sink: queue.Queue = queue.Queue()
        try:
            c.busy = True
            if not c.ready.wait(60) or not c.alive():
                return self._json(503, {"error": "omp did not become ready"})
            failed = c.fence_failed()
            if failed:
                log(f"omp for {key[:40]} is running without its guard; stopped: {failed}")
                with children_lock:
                    children.pop(key, None)
                c.stop()
                return self._json(503, {"error": f"the guard did not load, so no turn runs: {failed}"})
            c.sink = sink
            c.send({"type": "prompt", "message": text})
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            listening = True
            while True:
                try:
                    frame = sink.get(timeout=SILENCE)
                except queue.Empty:
                    oldest = min(c.tools.values(), default=None)
                    if oldest is not None and time.time() - oldest < TOOL_CAP:
                        continue            # a tool is still at work
                    c.send({"type": "abort"})
                    why = (f"a tool ran for more than {int(TOOL_CAP)}s" if oldest is not None
                           else f"no word from omp in {int(SILENCE)}s")
                    frame = {"type": "end", "status": "error", "message": why}
                if listening:
                    try:
                        self.wfile.write((json.dumps(frame) + "\n").encode())
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        # The portal went away. The turn goes on -- OpenCode's do
                        # too -- and its answer is had from /v1/last.
                        listening = False
                if frame.get("type") == "end":
                    break
        finally:
            c.sink = None
            c.busy = False
            c.last_used = time.time()
            c.lock.release()
        self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # The portal closing a kept-alive connection is not an error worth a
        # traceback in the journal; anything else still is.
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main() -> None:
    if not PASSWORD:
        sys.exit("OMP_SERVE_PASSWORD is not set; refusing to serve a shell without one")
    if GUARD and not os.path.isfile(GUARD):
        sys.exit(f"OMP_GUARD names {GUARD}, which is not there; refusing to run omp unfenced")
    if GUARD and not os.path.isfile(os.environ.get("GUARD_CONFIG", "")):
        sys.exit("GUARD_CONFIG is not a file; the guard would refuse everything")
    STATE.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=reaper, daemon=True).start()

    def _stop(*_):
        with children_lock:
            for c in children.values():
                c.stop()
        os._exit(0)
    signal.signal(signal.SIGTERM, _stop)
    log(f"omp-serve on 127.0.0.1:{PORT} ({BIN}, model {MODEL or 'default'})")
    Server(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
