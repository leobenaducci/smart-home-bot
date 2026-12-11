#!/usr/bin/env python3
"""omp-serve and the guard it loads into omp.

Run: ./.venv/bin/python deploy/test_omp_serve.py

The daemon is driven against a fake omp that speaks the RPC frames measured
from omp 18.12.6 on 2026-11-28 (ready, message_update, tool_execution_*,
turn_end, prompt_result, and the abort reply). The guard is run under node
with the rules the deployer actually renders, because a guard tested against
rules written for the test is a guard tested against nothing.

Everything lives in a scratch directory; nothing here reads or writes the
household's state.
"""
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy"))
import deploy as D  # noqa: E402

failures = 0


def check(label, cond, detail=""):
    global failures
    failures += not cond
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + repr(detail)[:400]}")


SCRATCH = Path(tempfile.mkdtemp(prefix="omp-serve-test-"))

# --- the guard ----------------------------------------------------------------

print("\nthe guard applies the deployer's own rules")
# Paths the guard only reasons about, never opens -- and deliberately not under
# /tmp, which it allows, so "another member's checkout" is really outside.
WS = Path("/srv/state/nanobot-code-workspace/user1")
rules = json.loads(D.build_omp_guard(workspace="/srv/state/nanobot-code-workspace",
                                     improve="/srv/state/improve", member="user1",
                                     home="/home/someone"))
check("the shell rules are OpenCode's, entry for entry",
      rules["bash"] == D.PROGRAMMER_BASH_RULES, list(rules["bash"])[:5])
(SCRATCH / "guard.json").write_text(json.dumps(rules), encoding="utf-8")

CASES = [
    # (label, tool, input, refused?)
    ("a file in the checkout", "read", {"path": "proj/app.py"}, False),
    ("an absolute path in the checkout", "read", {"path": f"{WS}/proj/app.py"}, False),
    ("a file outside it", "read", {"path": "/etc/hostname"}, True),
    ("another member's checkout", "read", {"path": str(WS.parent / "user2" / "x")}, True),
    ("climbing out with ..", "write", {"path": "../user2/x"}, True),
    ("an edit names its file in the hunk header", "edit",
     {"input": "[/etc/passwd#0F46]\nPUT 1.:\n+x"}, True),
    ("an edit in the checkout", "edit", {"input": "[proj/app.py#0F46]\nPUT 1.:\n+x"}, False),
    ("a test run", "bash", {"command": "cd proj && python3 -m pytest -q"}, False),
    ("reading what is on a branch", "bash", {"command": "git log --oneline -5"}, False),
    ("listing branches", "bash", {"command": "git branch"}, False),
    ("making one by hand", "bash", {"command": "git switch -c x"}, True),
    ("merging behind a cd", "bash", {"command": "cd proj && git checkout master && git merge x"}, True),
    ("pointing git at another tree", "bash", {"command": "git -C . merge master"}, True),
    ("the refused read, by cat (measured)", "bash", {"command": "cat /etc/hostname"}, True),
    ("a cd out of the checkout", "bash", {"command": "cd ~/otro-proyecto && ls"}, True),
    ("a redirect to /dev/null", "bash", {"command": "make 2>/dev/null"}, False),
    ("a system binary by path", "bash", {"command": "/usr/bin/env python3 -V"}, False),
    ("scratch space in /tmp", "bash", {"command": "mktemp -d /tmp/x.XXXX"}, False),
    ("the benchmark's answer key", "bash", {"command": "grep x bench/cases.json"}, True),
    ("a workdir outside", "bash", {"command": "ls", "workdir": "/etc"}, True),
    ("listing branches behind a cd (measured 2026-12-09)", "bash",
     {"command": "cd proj && git branch -a"}, False),
    ("listing branches into a pager", "bash", {"command": "git branch -a | head"}, False),
    ("listing branches with stderr folded in", "bash", {"command": "git branch -a 2>&1"}, False),
    ("deleting one behind a listing", "bash", {"command": "git branch -a && git branch -D x"}, True),
    ("a commit whose message holds a separator", "bash", {"command": 'git commit -m "a && b"'}, True),
    ("a delete inside a substitution", "bash", {"command": "echo $(git branch -D x)"}, True),
    ("a branch listing with an extra argument", "bash", {"command": "git branch -a -D x"}, True),
]
if shutil.which("node"):
    driver = SCRATCH / "drive_guard.mts"
    driver.write_text(textwrap.dedent(f"""
        import guard from {json.dumps(str(ROOT / 'deploy/host/omp/guard.ts'))};
        let handler: any;
        guard({{ on: (name: string, fn: any) => {{ if (name === "tool_call") handler = fn; }} }});
        const cases = JSON.parse(process.argv[2]);
        const out = [];
        for (const [tool, input] of cases)
          out.push(await handler({{ type: "tool_call", toolName: tool, input }}, {{ cwd: {json.dumps(str(WS))} }}) || null);
        console.log(JSON.stringify(out));
    """), encoding="utf-8")
    run = subprocess.run(
        ["node", "--experimental-strip-types", "--no-warnings", str(driver),
         json.dumps([[t, i] for _, t, i, _ in CASES])],
        capture_output=True, text=True, env={**os.environ, "GUARD_CONFIG": str(SCRATCH / "guard.json")})
    got = json.loads(run.stdout or "[]") if run.returncode == 0 else []
    check("node ran the guard", run.returncode == 0 and len(got) == len(CASES), run.stderr[-600:])
    for (label, _, _, refused), res in zip(CASES, got):
        check(f"{'refused' if refused else 'allowed'}: {label}",
              bool(res and res.get("block")) == refused, res)
    git_refusal = got[10] if len(got) > 10 else {}
    check("a git refusal names the tools to use instead",
          "create_branch" in str((git_refusal or {}).get("reason")), git_refusal)

    print("\nwith no rules file the guard refuses the shell rather than allowing it")
    run = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(driver),
                          json.dumps([["bash", {"command": "ls"}]])],
                         capture_output=True, text=True,
                         env={**os.environ, "GUARD_CONFIG": str(SCRATCH / "missing.json")})
    res = json.loads(run.stdout or "[null]")[0]
    check("ls is refused", bool(res and res.get("block")), (res, run.stderr[-300:]))
else:
    print("  SKIP  no node here")

# --- the daemon ----------------------------------------------------------------

print("\nomp-serve against a fake omp")
FAKE = SCRATCH / "fake-omp"
FAKE.write_text(textwrap.dedent(f"""\
    #!{sys.executable}
    import json, os, sys, time, threading
    log = os.environ["FAKE_LOG"]
    with open(log, "a") as f:
        f.write(json.dumps({{"argv": sys.argv[1:], "pid": os.getpid()}}) + "\\n")
    def out(o):
        sys.stdout.write(json.dumps(o) + "\\n"); sys.stdout.flush()
    if "-e" in sys.argv and os.environ.get("FAKE_BAD_EXT"):
        sys.stderr.write("Failed to load extension " + sys.argv[sys.argv.index("-e") + 1] + ": nope\\n")
        sys.stderr.flush()
    out({{"type": "ready"}})
    last = ""
    aborted = threading.Event()
    def turn(rid, text):
        global last
        out({{"type": "response", "id": rid, "command": "prompt", "success": True}})
        out({{"type": "agent_start"}})
        if text in ("longtool", "stucktool"):
            out({{"type": "tool_execution_start", "toolCallId": "t1", "toolName": "bash",
                 "args": {{"command": "ctest"}}}})
            for _ in range(int(os.environ.get("FAKE_TOOL_TICKS", "50"))):
                if aborted.is_set():
                    out({{"type": "prompt_result", "id": rid, "status": "aborted"}})
                    return
                time.sleep(0.05)
            if text == "stucktool":
                for _ in range(400):
                    if aborted.is_set():
                        out({{"type": "prompt_result", "id": rid, "status": "aborted"}})
                        return
                    time.sleep(0.05)
            out({{"type": "tool_execution_end", "toolCallId": "t1", "toolName": "bash",
                 "result": {{"content": [{{"type": "text", "text": "100% tests passed"}}]}}, "isError": False}})
        if text == "slow":
            for _ in range(200):
                if aborted.is_set():
                    out({{"type": "tool_execution_end", "toolCallId": "c9", "toolName": "bash",
                         "result": {{"content": [{{"type": "text", "text": "[Command cancelled]"}}]}},
                         "isError": True}})
                    out({{"type": "prompt_result", "id": rid, "status": "aborted"}})
                    return
                time.sleep(0.05)
        out({{"type": "message_update", "assistantMessageEvent": {{"type": "thinking_delta", "delta": "hmm"}}}})
        out({{"type": "tool_execution_start", "toolCallId": "c1", "toolName": "bash",
             "args": {{"command": "pytest -q"}}}})
        out({{"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash",
             "result": {{"content": [{{"type": "text", "text": "1 passed"}}]}}, "isError": False}})
        out({{"type": "turn_end"}})
        for piece in ("Done: ", text):
            out({{"type": "message_update", "assistantMessageEvent": {{"type": "text_delta", "delta": piece}}}})
        last = "Done: " + text
        out({{"type": "agent_end", "messages": []}})
        out({{"type": "prompt_result", "id": rid, "status": "completed", "sessionSettled": True}})
    for line in sys.stdin:
        cmd = json.loads(line)
        if cmd["type"] == "prompt":
            aborted.clear()
            open(os.path.join(sys.argv[sys.argv.index("--session-dir") + 1], "s.jsonl"), "a").write("x\\n")
            threading.Thread(target=turn, args=(cmd["id"], cmd["message"])).start()
        elif cmd["type"] == "abort":
            aborted.set()
            out({{"type": "response", "id": cmd["id"], "command": "abort", "success": True}})
        elif cmd["type"] == "get_last_assistant_text":
            out({{"type": "response", "id": cmd["id"], "command": "get_last_assistant_text",
                 "success": True, "data": {{"text": last}}}})
"""), encoding="utf-8")
FAKE.chmod(0o755)

with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
FAKE_LOG = SCRATCH / "fake.log"
env = {**os.environ, "OMP_SERVE_PORT": str(PORT), "OMP_SERVE_PASSWORD": "pw", "OMP_BIN": str(FAKE),
       "OMP_SERVE_STATE": str(SCRATCH / "state"), "OMP_SERVE_CWD": str(SCRATCH),
       "OMP_MODEL": "home/m", "OMP_IDLE_SECONDS": "3", "FAKE_LOG": str(FAKE_LOG),
       "OMP_EXTRA_MODELS": "anthropic/claude-haiku-5-5", "OMP_CLOUD_THINKING": "medium",
       "OMP_REAP_EVERY": "0.5", "CLAUDE_CONFIG_DIR": "/nope",
       # The child gets an allowlist of the environment; FAKE_LOG is named into it.
       "OMP_PASS_ENV": "FAKE_LOG,FAKE_BAD_EXT",
       "OMP_GUARD": str(ROOT / "deploy/host/omp/guard.ts"), "GUARD_CONFIG": str(SCRATCH / "guard.json")}
server = subprocess.Popen([sys.executable, str(ROOT / "deploy/host/omp-serve.py")], env=env,
                          stderr=open(SCRATCH / "serve.err", "w"))
AUTH = "Basic " + base64.b64encode(b"omp:pw").decode()


def call(method, path, body=None, auth=AUTH, stream=False):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": auth, "Content-Type": "application/json"})
    try:
        r = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    if stream:
        return r.status, [json.loads(line) for line in r if line.strip()]
    return r.status, json.loads(r.read())


try:
    for _ in range(50):
        try:
            if call("GET", "/v1/health")[0] == 200:
                break
        except OSError:
            time.sleep(0.1)
    code, frames = call("POST", "/v1/turn", {"key": "conv-a", "text": "hello"}, stream=True)
    assert isinstance(frames, list), (code, frames)
    kinds = [f["type"] for f in frames]
    check("a turn streams thinking, the tool, its result, a step, the text and the end",
          kinds == ["thinking", "tool", "result", "step", "text", "text", "end"], kinds)
    check("the tool carries its name and arguments",
          frames[1] == {"type": "tool", "id": "c1", "name": "bash", "args": {"command": "pytest -q"}},
          frames[1])
    check("the result carries its output and whether it failed",
          frames[2]["output"] == "1 passed" and frames[2]["error"] is False, frames[2])
    check("the turn ends completed", frames[-1] == {"type": "end", "status": "completed"}, frames[-1])
    last = call("GET", "/v1/last?key=conv-a")
    check("the answer is there afterwards", last[1].get("text") == "Done: hello", last)

    argv = [json.loads(line)["argv"] for line in FAKE_LOG.read_text().splitlines()]
    first = argv[0]
    check("omp runs thinking off, on the model given, in the checkout root, with the fence",
          first[first.index("--thinking") + 1] == "off" and "home/m" in first
          and first[first.index("--cwd") + 1] == str(SCRATCH) and "--no-skills" in first, first)
    check("a first turn does not resume anything", "--continue" not in first, first)

    call("POST", "/v1/turn", {"key": "conv-a", "text": "again"}, stream=True)
    check("the same conversation reuses its process", len(FAKE_LOG.read_text().splitlines()) == 1,
          FAKE_LOG.read_text())
    call("POST", "/v1/turn", {"key": "conv-b", "text": "other"}, stream=True)
    check("another conversation gets its own", len(FAKE_LOG.read_text().splitlines()) == 2)

    print("\na turn may name the cloud model, and nothing else")
    call("POST", "/v1/turn", {"key": "conv-cloud", "text": "hi", "model": "anthropic/claude-haiku-5-5"},
         stream=True)
    argvc = [json.loads(line)["argv"] for line in FAKE_LOG.read_text().splitlines()][-1]
    check("its omp runs on the model the turn named", argvc[argvc.index("--model") + 1]
          == "anthropic/claude-haiku-5-5", argvc)
    check("at the cloud model's own thinking level, not the local one's",
          argvc[argvc.index("--thinking") + 1] == "medium", argvc)
    code, body = call("POST", "/v1/turn", {"key": "conv-bad", "text": "hi", "model": "anthropic/other"})
    check("a model the server was not given is refused", code == 400, (code, body))
    argvb = [json.loads(line)["argv"] for line in FAKE_LOG.read_text().splitlines()]
    check("and no omp was started for it", len(argvb) == 3, len(argvb))

    print("\nidle processes stop; the conversation resumes")
    time.sleep(4.5)
    code, health = call("GET", "/v1/health")
    check("both stopped after the idle time", health.get("children") == 0, health)
    call("POST", "/v1/turn", {"key": "conv-a", "text": "back"}, stream=True)
    argv = [json.loads(line)["argv"] for line in FAKE_LOG.read_text().splitlines()]
    check("coming back starts omp with --continue in the same session directory",
          "--continue" in argv[-1]
          and argv[-1][argv[-1].index("--session-dir") + 1] == first[first.index("--session-dir") + 1],
          argv[-1])

    print("\nabort, auth, one turn at a time")
    import threading
    got = {}
    t = threading.Thread(target=lambda: got.update(r=call("POST", "/v1/turn", {"key": "conv-c", "text": "slow"},
                                                          stream=True)))
    t.start()
    time.sleep(0.8)
    check("a second turn on a busy conversation is refused, not queued",
          call("POST", "/v1/turn", {"key": "conv-c", "text": "x"})[0] == 409)
    check("abort is accepted while it runs", call("POST", "/v1/abort", {"key": "conv-c"})[1] == {"ok": True})
    t.join(10)
    frames = got.get("r", (0, []))[1]
    check("and the turn ends aborted, the cancelled command shown failed",
          frames and frames[-1].get("status") == "aborted" and frames[-2].get("error") is True, frames)
    check("abort with nothing running says so", call("POST", "/v1/abort", {"key": "conv-c"})[1] == {"ok": False})

    print("\na turn stopped as stuck does not resume the loop it was stopped for")
    call("POST", "/v1/turn", {"key": "conv-c", "text": "after a plain stop"}, stream=True)
    argv = [json.loads(line)["argv"] for line in FAKE_LOG.read_text().splitlines()]
    started = len(argv)
    check("an abort marked fresh_next is accepted",
          "ok" in call("POST", "/v1/abort", {"key": "conv-c", "fresh_next": True})[1])
    call("POST", "/v1/turn", {"key": "conv-c", "text": "start over"}, stream=True)
    argv = [json.loads(line)["argv"] for line in FAKE_LOG.read_text().splitlines()]
    check("the next turn starts a new omp", len(argv) == started + 1, argv[started:])
    check("and it does not --continue the stuck session", "--continue" not in argv[-1], argv[-1])
    sdir = Path(argv[-1][argv[-1].index("--session-dir") + 1])
    check("the stuck session is kept aside, not deleted", any((sdir / "stale").glob("*/*.jsonl")),
          list(sdir.rglob("*")))
    check("the marker is gone, so the turn after resumes normally", not (sdir / "start-fresh").exists())
    check("no password, no turn",
          call("POST", "/v1/turn", {"key": "k", "text": "x"}, auth="Basic " + base64.b64encode(b"omp:no").decode())[0]
          == 401)
    check("no key, no turn", call("POST", "/v1/turn", {"text": "x"})[0] == 400)
finally:
    server.terminate()
    server.wait(10)

print("\na tool at work is not silence; one past the cap is stopped")
PORT3 = PORT + 1
server3 = subprocess.Popen([sys.executable, str(ROOT / "deploy/host/omp-serve.py")],
                           env={**env, "OMP_SERVE_PORT": str(PORT3), "OMP_SILENCE_SECONDS": "0.5",
                                "OMP_TOOL_CAP_SECONDS": "4", "OMP_SERVE_STATE": str(SCRATCH / "state3"),
                                "OMP_THINKING": "high"},
                           stderr=open(SCRATCH / "serve3.err", "w"))
try:
    for _ in range(50):
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT3}/v1/health"), timeout=2)
            break
        except OSError:
            time.sleep(0.1)
    def call3(text):
        req = urllib.request.Request(f"http://127.0.0.1:{PORT3}/v1/turn", method="POST",
                                     data=json.dumps({"key": "k-" + text, "text": text}).encode(),
                                     headers={"Authorization": AUTH, "Content-Type": "application/json"})
        return [json.loads(line) for line in urllib.request.urlopen(req, timeout=30) if line.strip()]
    frames = call3("longtool")
    check("a 2.5 s tool under a 0.5 s silence limit runs to its end",
          frames[-1] == {"type": "end", "status": "completed"} or frames[-1].get("status") == "completed", frames[-3:])
    argv3 = [json.loads(line)["argv"] for line in FAKE_LOG.read_text().splitlines()][-1]
    check("the level the deployer wrote reaches omp (OMP_THINKING=high)",
          argv3[argv3.index("--thinking") + 1] == "high", argv3)
    frames = call3("stucktool")
    check("a tool still running past the cap is aborted, saying so",
          frames and frames[-1].get("type") == "end" and frames[-1].get("status") in ("error", "aborted")
          and any("more than 4s" in str(f.get("message", "")) for f in frames), frames[-3:])
finally:
    server3.terminate()
    server3.wait(10)

print("\na guard omp could not load stops the turn instead of running it unfenced")
server = subprocess.Popen([sys.executable, str(ROOT / "deploy/host/omp-serve.py")],
                          env={**env, "FAKE_BAD_EXT": "1"}, stderr=open(SCRATCH / "serve2.err", "w"))
try:
    for _ in range(50):
        try:
            if call("GET", "/v1/health")[0] == 200:
                break
        except OSError:
            time.sleep(0.1)
    code, body = call("POST", "/v1/turn", {"key": "fenceless", "text": "hello"})
    check("the turn is refused with why", code == 503 and "guard" in body.get("error", ""), (code, body))
    check("and that omp is not kept", call("GET", "/v1/health")[1].get("children") == 0)
finally:
    server.terminate()
    server.wait(10)

print("\nomp-serve refuses to start without a password, or without its guard")
r = subprocess.run([sys.executable, str(ROOT / "deploy/host/omp-serve.py")],
                   env={**env, "OMP_GUARD": str(SCRATCH / "nowhere.ts")}, capture_output=True, text=True,
                   timeout=10)
check("a guard that is not there is a refusal to start", r.returncode != 0 and "unfenced" in r.stderr,
      r.stderr)
r = subprocess.run([sys.executable, str(ROOT / "deploy/host/omp-serve.py")],
                   env={**env, "OMP_SERVE_PASSWORD": ""}, capture_output=True, text=True, timeout=10)
check("it exits saying why", r.returncode != 0 and "OMP_SERVE_PASSWORD" in r.stderr, r.stderr)

print("scratch", SCRATCH) if failures else shutil.rmtree(SCRATCH, ignore_errors=True)
print()
if failures:
    print(f"{failures} check(s) failed")
    sys.exit(1)
print("all checks passed")
