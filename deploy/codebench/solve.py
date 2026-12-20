#!/usr/bin/env python3
"""One attempt at one coding problem, inside the benchmark's sandbox container.

    docker run -i ... home-stack-codebench < job.json

stdin is the job, read whole before anything else runs:

    {"problem": "cpp-lru", "task": "...", "check": "make -s test",
     "hidden": "<command>", "hidden_files": {"tests/x.cpp": "..."},
     "protected": ["tests/", "Makefile"], "base_url": "http://server:8080/v1",
     "model": "bench", "context": 32768, "timeout": 900, "thinking": "high",
     "omp": {"models.yml": "…", "config.yml": "…", "persona.md": "…"}}

`omp` is the Programmer's own harness configuration, written by the deployer's
functions (admin/codebench.py, `omp_files`): this file renders none of it. An
`api_key`, when the server wants one, is handed to omp in its environment.

The problem's starting files are in the image (/bench/problems/<id>/start);
the hidden tests are only ever in this process's memory until grading, after
omp has exited -- the model can read the whole filesystem.

stdout is one JSON object per line, for admin/codebench.py to relay:

    {"ev": "step", ...}     as the model works: a tool call, its text, a turn
    {"ev": "result", ...}   once, at the end: the grade and everything measured

Grading: the protected paths (the tests, the Makefile) are put back as they
were, the build directory is removed, then the visible check runs, then the
hidden tests are added and their command runs. A pass is both green with the
protected paths untouched. Editing the tests is reported, and graded against
the real ones rather than the model's.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

PROBLEMS = Path(os.environ.get("CODEBENCH_PROBLEMS", "/bench/problems"))
WORK = Path(os.environ.get("CODEBENCH_WORK", "/home/bench/work"))
OMP = os.environ.get("CODEBENCH_OMP", "omp")
# What omp-serve gives a Programmer turn (deploy/host/omp-serve.py, TOOLS).
TOOLS = "read,bash,edit,write,grep,glob,todo"
CHECK_TIMEOUT = 300
MAX_STEPS = 400
CLIP = 600
DIFF_CLIP = 40_000
# Tokens per reply: what the Programmer gives its local model (deploy.py,
# the fallback's `limit.output`), so a model is measured as it would be used.
# It was 8192 here, and Bonsai -- which thinks for minutes before acting --
# was cut off mid-thought twice and ended its turn with nothing (2026-10-02).
OUTPUT_LIMIT = 16384


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def clip(text, n: int = CLIP) -> str:
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    return text if len(text) <= n else text[: n - 1] + "…"


def git(repo: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=check).stdout


def make_repo(start: Path, repo: Path) -> None:
    shutil.copytree(start, repo)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=bench@example.org", "-c", "user.name=bench", "commit", "-qm", "start")


def omp_command(job: dict, repo: Path, agent: Path) -> list[str]:
    """One print-mode run, with the flags a Programmer turn has (omp-serve.py):
    no skills, extensions or LSP, the persona appended, the same tools. No
    guard: it fences a household's files, and there are none in here."""
    cmd = [OMP, "-p", "--mode", "json", "--no-title", "--no-skills", "--no-extensions", "--no-lsp",
           "--no-session", "--thinking", str(job.get("thinking") or "off"), "--tools", TOOLS,
           "--model", f"bench/{job['model']}", "--cwd", str(repo)]
    if (agent / "persona.md").is_file():
        cmd += ["--append-system-prompt", str(agent / "persona.md")]
    return [*cmd, job["task"]]


# -- reading omp's events ------------------------------------------------------
# Stream plumbing: the whole of each is in `message_end` and `tool_execution_end`.
_QUIET = {"session", "agent_start", "agent_end", "turn_end", "message_start", "message_update",
          "tool_execution_update", "tool_stream_update"}


def _text(result) -> str:
    """A tool result's text, whatever shape omp gave it."""
    if isinstance(result, dict):
        parts = result.get("content")
        if isinstance(parts, list):
            return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
        return "" if parts is None else str(parts)
    return "" if result is None else str(result)


class Events:
    """omp's `--mode json` stream, folded into steps and totals.

    Read defensively: an event this does not know is counted, not fatal, so a
    newer omp degrades the report rather than the run."""

    def __init__(self, t0: float):
        self.t0 = t0
        self.steps: list[dict] = []
        self.turns = 0
        self.tools = 0
        self.tool_errors = 0
        self.tokens = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0}
        self.errors: list[str] = []
        self.unknown: dict[str, int] = {}
        self.final_text = ""
        self.stopped = False
        self.cut_off = 0           # replies that ended at the output limit
        self.pending: dict[str, tuple[float, dict]] = {}   # tool call -> (started, args)

    def feed(self, line: str) -> list[dict]:
        """One line of output; the steps it made (a reply can hold several)."""
        try:
            ev = json.loads(line)
        except ValueError:
            return []
        if not isinstance(ev, dict):
            return []
        kind = str(ev.get("type") or "")
        at = round(time.time() - self.t0, 1)
        made: list[dict] = []
        if kind == "turn_start":
            self.turns += 1
        elif kind == "tool_execution_start":
            self.pending[str(ev.get("toolCallId"))] = (time.time(), ev.get("args") or {})
        elif kind == "tool_execution_end":
            began, args = self.pending.pop(str(ev.get("toolCallId")), (None, {}))
            failed = bool(ev.get("isError"))
            self.tools += 1
            self.tool_errors += int(failed)
            title = (args.get("command") or args.get("path") or args.get("pattern") or ""
                     ) if isinstance(args, dict) else ""
            made.append({"at": at, "kind": "tool", "tool": str(ev.get("toolName") or "?"),
                         "title": clip(title, 200), "status": "error" if failed else "completed",
                         "input": clip(args or ""), "output": clip(_text(ev.get("result"))),
                         "seconds": round(time.time() - began, 1) if began else None})
        elif kind == "message_end":
            msg = ev.get("message") or {}
            if msg.get("role") != "assistant":
                return []
            use = msg.get("usage") or {}
            for ours, theirs in (("input", "input"), ("output", "output"),
                                 ("reasoning", "reasoningTokens"), ("cache_read", "cacheRead")):
                self.tokens[ours] += int(use.get(theirs) or 0)
            for part in msg.get("content") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "thinking" and str(part.get("thinking") or "").strip():
                    made.append({"at": at, "kind": "thinking", "text": clip(part["thinking"].strip(), 800)})
                elif part.get("type") == "text" and str(part.get("text") or "").strip():
                    self.final_text = part["text"].strip()
                    made.append({"at": at, "kind": "text", "text": clip(self.final_text, 1500)})
            reason = str(msg.get("stopReason") or "").lower()
            # A reply that ran out of tokens otherwise reads as the model
            # simply stopping.
            if reason in ("length", "max_tokens"):
                self.cut_off += 1
                made.append({"at": at, "kind": "error",
                             "text": f"the reply reached the output limit ({OUTPUT_LIMIT} tokens) and was cut off"})
            elif reason == "error":
                said = clip(msg.get("errorMessage") or "the model failed", 400)
                self.errors.append(said)
                made.append({"at": at, "kind": "error", "text": said})
        elif kind not in _QUIET:
            self.unknown[kind] = self.unknown.get(kind, 0) + 1
        self.steps.extend(made[: max(0, MAX_STEPS - len(self.steps))])
        return made


# -- grading -------------------------------------------------------------------
def run_check(repo: Path, command: str) -> dict:
    t0 = time.time()
    try:
        r = subprocess.run(["bash", "-c", command], cwd=repo, capture_output=True, text=True,
                           timeout=CHECK_TIMEOUT, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        ok, out = r.returncode == 0, (r.stdout + r.stderr)
    except subprocess.TimeoutExpired as exc:
        ok, out = False, f"timed out after {CHECK_TIMEOUT}s\n" + str(exc.stdout or "")[-2000:]
    return {"ok": ok, "seconds": round(time.time() - t0, 1), "output": out[-3000:]}


def under(path: str, protected: list[str]) -> bool:
    return any(path == p.rstrip("/") or (p.endswith("/") and path.startswith(p)) for p in protected)


def grade(repo: Path, job: dict) -> dict:
    protected = list(job.get("protected") or [])
    git(repo, "add", "-A")
    changed = [p for p in git(repo, "diff", "--cached", "--name-only", "HEAD").splitlines() if p]
    stat = git(repo, "diff", "--cached", "--stat", "HEAD")
    diff = git(repo, "diff", "--cached", "HEAD")
    touched = [p for p in changed if under(p, protected)]
    # The real tests, whatever the model did to them.
    if protected:
        git(repo, "reset", "-q", "HEAD", "--", *protected, check=False)
        git(repo, "checkout", "-q", "HEAD", "--", *protected, check=False)
        git(repo, "clean", "-qfd", "--", *protected, check=False)
    shutil.rmtree(repo / "build", ignore_errors=True)
    visible = run_check(repo, job["check"])
    for rel, text in (job.get("hidden_files") or {}).items():
        dest = repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    hidden = run_check(repo, job["hidden"]) if job.get("hidden") else {"ok": True, "seconds": 0, "output": ""}
    return {"pass": visible["ok"] and hidden["ok"] and not touched,
            "visible": visible, "hidden": hidden, "tests_untouched": not touched, "touched": touched,
            "changed": changed, "diff_stat": stat.strip()[-2000:], "diff": diff[:DIFF_CLIP],
            "diff_clipped": len(diff) > DIFF_CLIP}


# -- the attempt ---------------------------------------------------------------
def attempt(job: dict) -> dict:
    pid = job["problem"]
    start = PROBLEMS / pid / "start"
    repo = WORK / pid
    shutil.rmtree(repo, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    make_repo(start, repo)
    agent = Path.home() / ".omp-bench"
    shutil.rmtree(agent, ignore_errors=True)
    agent.mkdir(parents=True)
    for name in ("models.yml", "config.yml", "persona.md"):
        (agent / name).write_text(str((job.get("omp") or {}).get(name) or ""), encoding="utf-8")
    env = {**os.environ, "PI_CODING_AGENT_DIR": str(agent), "PYTHONDONTWRITEBYTECODE": "1",
           # The name models.yml gives the key by; any word where none is asked.
           "PROGRAMMER_LOCAL_API_KEY": str(job.get("api_key") or "none")}
    log = WORK / "omp.log"
    t0 = time.time()
    events = Events(t0)
    emit({"ev": "started", "problem": pid})
    timed_out = False
    with open(log, "w") as err:
        proc = subprocess.Popen(omp_command(job, repo, agent), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=err, text=True, cwd=repo,
                                env=env, start_new_session=True)
        deadline = t0 + int(job.get("timeout") or 900)

        def kill(*_):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        # A stop from the admin page is a SIGTERM to this process (docker
        # stop): end omp and still report what happened so far.
        def stop(*_):
            events.stopped = True
            kill()

        signal.signal(signal.SIGTERM, stop)
        # Read on a thread of its own: omp writes many lines at once, and
        # waiting on the pipe's file descriptor misses the ones already
        # buffered -- the last of them would be lost when the process ends.
        lines: queue.Queue = queue.Queue()

        def read():
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)

        threading.Thread(target=read, daemon=True).start()
        while True:
            if time.time() > deadline:
                timed_out = True
                kill()
                break
            try:
                line = lines.get(timeout=1)
            except queue.Empty:
                # Something omp started may still hold the pipe after it ended.
                if proc.poll() is not None:
                    break
                continue
            if line is None:
                break
            for step in events.feed(line):
                emit({"ev": "step", **step})
        proc.wait()
        kill()                      # anything it left running in its group
    seconds = round(time.time() - t0, 1)
    try:
        log_tail = log.read_text(errors="replace")[-3000:]
    except OSError:
        log_tail = ""
    graded = grade(repo, job)
    return {"ev": "result", "problem": pid, **graded, "seconds": seconds, "timed_out": timed_out,
            "stopped": events.stopped, "exit_code": proc.returncode,
            "turns": events.turns, "cut_off": events.cut_off, "tool_calls": events.tools, "tool_errors": events.tool_errors,
            "tokens": events.tokens, "errors": events.errors[:5], "unknown_events": events.unknown,
            "final_text": clip(events.final_text, 3000), "steps": events.steps,
            "log_tail": log_tail if not graded["pass"] else ""}


ADDR_NO_RANDOMIZE = 0x0040000


def stable_layout() -> None:
    """Run everything below this process without address-space randomisation.

    The C++ problems build with AddressSanitizer, and ASan maps its shadow
    memory at fixed addresses. On a host whose `vm.mmap_rnd_bits` is 32 (Ubuntu
    24.04 and later) a randomised mapping sometimes lands on that range and the
    test binary dies at start with "AddressSanitizer:DEADLYSIGNAL" -- at random,
    for the model's own `make test` and for the grader's alike. A model then
    spends its whole budget chasing a crash that is not in its code: the Coder
    lost cpp-lru that way on 2026-12-03, Haiku its cpp-expr run.

    The personality bit is inherited by every child, so setting it here and
    re-executing covers omp, every shell it starts and the grading. Docker's
    default seccomp profile refuses this value; admin/codebench.py starts the
    sandbox with seccomp.json, which is that profile plus this one value. Under
    any other profile the call fails and the run goes on as before."""
    if os.environ.get("CODEBENCH_STABLE_LAYOUT"):
        return
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.personality.argtypes, libc.personality.restype = [ctypes.c_ulong], ctypes.c_int
        current = libc.personality(0xFFFFFFFF)
        if current == -1 or current & ADDR_NO_RANDOMIZE:
            return
        if libc.personality(current | ADDR_NO_RANDOMIZE) == -1:
            return
    except (OSError, AttributeError):
        return
    os.environ["CODEBENCH_STABLE_LAYOUT"] = "1"
    os.execv(sys.executable, [sys.executable, *sys.argv])


def main() -> int:
    stable_layout()
    job = json.loads(sys.stdin.read())
    try:
        emit(attempt(job))
    except Exception as exc:                                   # noqa: BLE001 -- reported, not raised
        emit({"ev": "result", "problem": job.get("problem"), "pass": False,
              "error": f"{type(exc).__name__}: {exc}"[:500]})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
