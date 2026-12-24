"""The Programmer's local-model turns on omp (oh-my-pi), through omp-serve.

Run: python local/test_omp_programmer.py   (needs Flask; skips loudly without it)

Go stays on opencode; only a turn the local model takes goes to the member's
omp-serve (deploy/host/omp-serve.py), which streams frames it has already
normalised. What would fail quietly if it were wrong:

- **Which turns go there.** Only local ones, only with the harness switched to
  omp, only for a member with an omp-serve of their own, and only while it
  answers. Anything else is the opencode turn it always was.
- **The watch.** A local turn going nowhere is handed to Go on the signs
  `_LocalWatch` counts. omp's tool frames have to reach it in the shape it
  reads, or a stuck model runs until somebody notices.
- **Stopping.** Closing the stream does not stop omp; the abort has to be sent,
  on a cancel and on a handover alike.
"""
import json
import os
import shutil
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-omp-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
_repo_i18n = os.path.join(SRC, "..", "..", "..", "i18n")
if not os.path.isdir(os.path.join(dst, "i18n")) and os.path.isdir(_repo_i18n):
    shutil.copytree(_repo_i18n, os.path.join(dst, "i18n"))
os.chdir(dst)

OMP = "http://127.0.0.1:4196"
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  OPENCODE_SERVERS="user1=http://127.0.0.1:4096",
                  OPENCODE_WORKSPACE_ROOT="/state/nanobot-code-workspace",
                  OPENCODE_API="v2", OPENCODE_PASSWORD="pw",
                  OPENCODE_FALLBACK="home/model.gguf", OPENCODE_LOCAL_FIRST="1",
                  PROGRAMMER_LOCAL_HARNESS="omp", OMP_SERVERS=f"user1={OMP}", OMP_PASSWORD="op")
LOGIN, MEMBER = "999000111", "user1"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write(json.dumps([{"username": LOGIN, "member": MEMBER, "nanobot_id": 2},
                        {"username": "999000222", "member": "user2", "nanobot_id": 3}]))

sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)[:600]}")
    if not cond:
        failures.append(label)


class FakeResp:
    def __init__(self, ok=True, status=200, payload=None, lines=None):
        self.ok, self.status_code = ok, status
        self._payload, self._lines = payload or {}, lines or []

    def json(self):
        return self._payload

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_lines(self):
        yield from self._lines

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class Fake:
    """`requests` for one turn: omp-serve's answers, and a record of every call."""

    def __init__(self, frames=(), health=True, turn_status=200, last=None):
        self.frames, self.health, self.turn_status, self.last = frames, health, turn_status, last
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        if url.endswith("/v1/health"):
            return FakeResp(payload={"healthy": self.health})
        if url.endswith("/v1/last"):
            return FakeResp(payload=self.last or {"text": "", "busy": False})
        if url.endswith("/api/event"):
            return FakeResp(lines=[])
        return FakeResp(payload={"data": {"id": "ses_x"}})

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        if url.endswith("/v1/turn"):
            if self.turn_status != 200:
                return FakeResp(ok=False, status=self.turn_status, payload={"error": "busy"})
            return FakeResp(lines=[json.dumps(f).encode() for f in self.frames])
        return FakeResp(payload={"data": {"id": "ses_x"}})

    def to(self, suffix, method="POST"):
        return [kw for m, u, kw in self.calls if m == method and u.endswith(suffix)]


emitted = []
real_emit = A._turn_emit
A._turn_emit = lambda t, ev: emitted.append(ev)
A._studio_card = lambda: {}


def run(frames=(), turn=None, **kw):
    emitted.clear()
    A._omp_health.clear()
    A.requests = Fake(frames, **kw)
    t = turn or A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:dev", "2026-09-02", None,
                            "programmer")
    t["backend"] = "opencode"
    return t, A._turn_attempt_opencode(t, "fix the test"), A.requests


def steps(kind):
    return [e["step"] for e in emitted if "step" in e and e["step"].get("type") == kind]


GOOD = [
    {"type": "thinking", "delta": "Let me look."},
    {"type": "tool", "id": "c1", "name": "read", "args": {"path": "proj/app.py"}},
    {"type": "result", "id": "c1", "name": "read", "error": False, "output": "1:def f(): pass"},
    {"type": "tool", "id": "c2", "name": "edit", "args": {"input": "[proj/app.py#0F46]\nPUT 1.:\n+x"}},
    {"type": "result", "id": "c2", "name": "edit", "error": False, "output": "[proj/app.py#11AA]"},
    {"type": "tool", "id": "c3", "name": "mcp__alfred_commit_changes", "args": {"project": "proj"}},
    {"type": "result", "id": "c3", "name": "mcp__alfred_commit_changes", "error": False,
     "output": "{\"action\": \"committed\"}"},
    {"type": "step"},
    {"type": "text", "delta": "Fixed it"},
    {"type": "text", "delta": " and committed."},
    {"type": "end", "status": "completed"},
]

print("a local turn runs on omp")
t, (err, retry), fake = run(GOOD)
check("it ends cleanly", err is None and retry is False, (err, retry))
sent = fake.to("/v1/turn")
check("it went to this member's omp-serve, with its password", sent and sent[0]["auth"] == ("omp", "op")
      and fake.calls[[c[1] for c in fake.calls].index(OMP + "/v1/turn")][1] == OMP + "/v1/turn", sent)
check("keyed on the local engine's own conversation key",
      sent and sent[0]["json"]["key"] == A.OPENCODE_LOCAL_PREFIX + t["chat_id"], sent)
check("and the message reaches it", sent and sent[0]["json"]["text"].endswith("fix the test"), sent)
check("no opencode session was made for it",
      not [u for m, u, _ in fake.calls if "127.0.0.1:4096" in u], [u for _, u, _ in fake.calls])
check("the answer is the text, the step break kept out of it", t["text"] == "Fixed it and committed.",
      t["text"])
check("the turn knows which harness ran it", t["harness"] == "omp" and t["engine"] == "local", t)
check("and tells the page, whose step box said opencode for every turn",
      {"harness": "omp"} in emitted, emitted[:4])
tool_steps = steps("tool")
check("each call is a step: read, edit, commit_changes (no mcp__ prefix)",
      [s["name"] for s in tool_steps] == ["read", "edit", "commit_changes"], tool_steps)
check("the edit says which file, though omp names it only in the hunk header",
      "app.py" in (tool_steps[1].get("detail") or ""), tool_steps[1])
check("its thinking is a note beside the steps, not the answer",
      steps("note") and "Let me look." in steps("note")[0]["text"] and "Let me" not in t["text"],
      steps("note"))
check("the person is told the local model is answering",
      any("hint" in e for e in emitted), emitted[:3])

check("a conversation about no project names none", "project" not in sent[0]["json"], sent)
about = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:dev", "2026-09-02", None, "programmer", project="engine")
t, _, fake = run([{"type": "tool", "id": "c1", "name": "edit",
                   "args": {"input": "@@:open src/a.cpp\n@@:find\nx\n@@:rep\ny\n@@:open src/b.cpp\n@@:find\nx\n@@:rep\ny"}},
                  {"type": "tool", "id": "c2", "name": "lsp",
                   "args": {"action": "references", "file": "src/a.cpp", "line": 3, "symbol": "draw"}},
                  {"type": "tool", "id": "c3", "name": "web_search", "args": {"query": "vulkan shadow bias"}},
                  {"type": "end", "status": "completed"}], turn=about)
check("one about a project works in its folder", fake.to("/v1/turn")[0]["json"].get("project") == "engine")
check("omp's own edit format, the language server and a search say what they are on",
      [s.get("detail") for s in steps("tool")]
      == ["src/a.cpp, src/b.cpp", "references draw src/a.cpp", "vulkan shadow bias"], steps("tool"))
about["project"] = A.IMPROVE_PROJECT
t, _, fake = run(GOOD, turn=about)
check("Alfred himself is not a checkout", "project" not in fake.to("/v1/turn")[0]["json"])

print("\na refusal from the guard is a failed step the model can read")
t, (err, retry), fake = run([
    {"type": "tool", "id": "g1", "name": "bash", "args": {"command": "cat /etc/hostname"}},
    {"type": "result", "id": "g1", "name": "bash", "error": True,
     "output": "refused: /etc/hostname is outside your workspace."},
    {"type": "text", "delta": "That file is outside my workspace."},
    {"type": "end", "status": "completed"}])
res = steps("result")
check("shown failed, with the reason", res and res[0]["ok"] is False
      and "outside your workspace" in (res[0].get("output") or res[0].get("summary") or ""), res)
check("and one refusal does not end the turn", err is None, err)
check("a turn whose last step failed is offered Go again", t.get("last_step_failed") is True, t)

print("\na local turn going nowhere is handed to Go, and omp is stopped")
failing = []
for i in range(A.LOCAL_ERROR_LIMIT + 2):
    failing += [{"type": "tool", "id": f"x{i}", "name": "bash", "args": {"command": f"make {i}"}},
                {"type": "result", "id": f"x{i}", "name": "bash", "error": True, "output": "boom"}]
failing.append({"type": "end", "status": "completed"})
t, (err, retry), fake = run(failing)
check("the turn stops, saying why, and is not handed to Go",
      err is None and retry is False and not t.get("go")
      and "programmer.local_stopped" not in t["text"] and t.get("last_step_failed") is True, (err, t["text"]))
check("after the failures it counts, not before", len(steps("tool")) == A.LOCAL_ERROR_LIMIT,
      len(steps("tool")))
check("omp is told to stop", fake.to("/v1/abort") and fake.to("/v1/abort")[0]["json"]["key"]
      == A.OPENCODE_LOCAL_PREFIX + t["chat_id"], fake.calls[-3:])
check("and to start the next turn fresh rather than resume the loop",
      fake.to("/v1/abort")[0]["json"].get("fresh_next") is True, fake.to("/v1/abort"))
_conv, _ = A._chat_id_conv(t["chat_id"].split(":"))
check("what omp was told is forgotten, so the next turn is handed the conversation",
      A._opencode_seen(f"{LOGIN}:{_conv}:omp") is None)

print("\nomp failing, or going away")
t, (err, retry), fake = run([{"type": "end", "status": "error", "message": "model server 500"}])
check("an error end stops the turn, and Go is not used", retry is False and not t.get("go")
      and not [u for _, u, _ in fake.calls if "4096" in u and "prompt" in u], (err, t["text"]))
t, (err, retry), fake = run([{"type": "text", "delta": "Half"}])
check("a stream that stops without an end is retried", retry is True and "part way" in (err or ""),
      (err, retry))
t, (err, retry), fake = run(turn_status=503)
check("omp-serve refusing the turn (no guard, no omp) stops it, without Go",
      retry is False and not t.get("go"), (err, t["text"]))

print("\na failure after the turn said something is filed after what it said")
_filed = []
_saved_append = A.append_user_history
A.append_user_history = lambda user, entry, *a, **k: _filed.append(entry) or True
ft = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:dev", "2026-09-02", None, "programmer")
ft["text"] = "Looking at the build log.\n\n---\n\n"
try:
    A._turn_deliver(ft, error="This house's model got stuck, and OpenCode Go is out for 3 hours.")
except Exception as e:  # noqa: BLE001 -- what follows filing is not under test
    pass
A.append_user_history = _saved_append
_txt = (_filed[0].get("text") if _filed else "") or ""
check("the reason is there, the dangling rule gone",
      "Go is out for 3 hours" in _txt and "Looking at the build log." in _txt
      and "---" not in _txt, _txt)

print("\na turn already running for the conversation is waited for, not doubled")
t, (err, retry), fake = run(turn_status=409, last={"text": "The earlier answer.", "busy": False})
check("its answer is taken", err is None and "The earlier answer." in t["text"], (err, t["text"]))

print("\ncancelling stops omp too")
t = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:dev", "2026-09-02", None, "programmer")
t.update(backend="opencode", harness="omp", oc_key=A.OPENCODE_LOCAL_PREFIX + t["chat_id"])
A.requests = Fake()
A._turn_cancel(t)
check("the abort is sent for its key", A.requests.to("/v1/abort")
      and A.requests.to("/v1/abort")[0]["json"]["key"] == t["oc_key"], A.requests.calls)
check("a person's Stop keeps the session (no fresh_next)",
      "fresh_next" not in A.requests.to("/v1/abort")[0]["json"], A.requests.to("/v1/abort"))

print("\nwhen the turn does not go to omp")
t, _, fake = run(GOOD, health=False)
check("omp-serve not answering: the local turn runs on opencode", not fake.to("/v1/turn")
      and t["harness"] == "opencode", [u for _, u, _ in fake.calls])
A.PROGRAMMER_LOCAL_HARNESS = "opencode"
t, _, fake = run(GOOD)
check("the harness switched to opencode: no omp at all",
      not [u for _, u, _ in fake.calls if u.startswith(OMP)], [u for _, u, _ in fake.calls])
A.PROGRAMMER_LOCAL_HARNESS = "omp"
_saved = A.OPENCODE_LOCAL_FIRST
A.OPENCODE_LOCAL_FIRST = False
t, _, fake = run(GOOD)
check("a Go turn is opencode's, whatever the harness", t["engine"] == "go"
      and not [u for _, u, _ in fake.calls if u.startswith(OMP)], [u for _, u, _ in fake.calls])
A.OPENCODE_LOCAL_FIRST = _saved
other = A._turn_new("999000222", "homeweb:999000222:2026-09-02:dev", "2026-09-02", None, "programmer")
check("a member without an omp-serve of their own is never sent to somebody else's",
      A._omp_url("999000222") == "", A._omp_url("999000222"))

print("with the cloud model on omp too (Go cancelled, 2026-12-10)")
A.PROGRAMMER_CLOUD_OMP_MODEL = "anthropic/claude-haiku-5-5"
cloud = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:cloud", "2026-09-02", None, "programmer")
cloud["force_engine"] = "go"
t, (err, retry), fake = run(GOOD, turn=cloud)
sent = fake.to("/v1/turn")
check("a cloud-engine turn runs on omp, with that model named", t["engine"] == "go"
      and t["harness"] == "omp" and sent and sent[0]["json"].get("model") == "anthropic/claude-haiku-5-5",
      (t.get("engine"), t.get("harness"), sent))
check("under the conversation's plain key, not the local engine's",
      sent and not sent[0]["json"]["key"].startswith(A.OPENCODE_LOCAL_PREFIX), sent)
check("and it is not announced as the local model", not [e for e in emitted if "hint" in e], emitted)
check("no opencode session was made for it",
      not [u for _, u, _ in fake.calls if u.startswith("http://127.0.0.1:4096")],
      [u for _, u, _ in fake.calls])
t, (err, retry), fake = run(GOOD)
sent = fake.to("/v1/turn")
check("the local turn is unchanged: no model field", sent and "model" not in sent[0]["json"], sent)
cloud = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:cloud2", "2026-09-02", None, "programmer")
cloud["force_engine"] = "go"
t, (err, retry), fake = run([{"type": "end", "status": "error", "message": "the tool crashed"}], turn=cloud)
check("a cloud failure that is not the provider being out is shown as the error it is",
      err and "tool crashed" in err and "local" not in err.lower() and retry is False
      and not A._go_is_out(), (err, retry))
cloud = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:cloud3", "2026-09-02", None, "programmer")
cloud["force_engine"] = "go"
t, (err, retry), fake = run([{"type": "end", "status": "error",
                              "message": "Your credit balance is too low to access the Anthropic API."}],
                            turn=cloud)
check("the cloud model's credit running out hands the turn to the local model",
      retry is True and "local model takes the turn" in (err or "") and A._go_is_out(), (err, retry))
check("for a while, with the wait said in the person's language", A._go_out["reset"] == A.t_for(LOGIN, "programmer.reset_hour") and A._go_out["reset"] in ("an hour", "una hora"), A._go_out)
t2 = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:cloud3", "2026-09-02", None, "programmer")
check("and the next attempt is the local engine", A._opencode_engine(t2, "go on") == "local")
A._go_out.update(until=0.0, reset="")
cloud = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:cloud5", "2026-09-02", None, "programmer")
cloud["force_engine"] = "go"
t, (err, retry), fake = run([{"type": "text", "delta": "Looking at the"},
                             {"type": "end", "status": "error",
                              "message": "Your credit balance is too low to access the Anthropic API."}],
                            turn=cloud)
check("out of credit after it said something: still handed over, by name, set apart",
      retry is True and t.get("escalate") is True and t["text"].endswith("\n\n---\n\n"),
      (err, retry, t.get("escalate"), t["text"][-30:]))
A._go_out.update(until=0.0, reset="")
cloud = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:cloud6", "2026-09-02", None, "programmer")
cloud["force_engine"] = "go"
t, (err, retry), fake = run(GOOD, turn=cloud, turn_status=401)
check("omp-serve refusing us (401) is an error, not the cloud being out",
      retry is False and not A._go_is_out() and "401" in (err or ""), (err, retry))
A._go_out.update(until=0.0, reset="")
A.PROGRAMMER_OMP_ONLY = True
cloud = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:cloud4", "2026-09-02", None, "programmer")
cloud["force_engine"] = "go"
t, (err, retry), fake = run(GOOD, turn=cloud, health=False)
check("omp down in omp-only mode: an error, not an opencode turn", retry is False
      and "omp" in (err or "").lower() and not [u for _, u, _ in fake.calls
                                                 if u.startswith("http://127.0.0.1:4096")],
      (err, [u for _, u, _ in fake.calls]))

print("\nopencode serve down does not send an omp turn to nanobot")
_saved_ready, _saved_attempt_oc = A._opencode_ready, A._turn_attempt_opencode
_ready_asked, _went = [], []
A._opencode_ready = lambda *a, **k: (_ready_asked.append(a) or False)
A._turn_attempt_opencode = lambda t, m: (_went.append(t["chat_id"]) or (None, False))
A.requests = Fake(GOOD)
cloud5 = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:cloud5", "2026-09-02", None, "programmer")
cloud5["force_engine"] = "go"
r = A._turn_attempt(cloud5, "http://nanobot.invalid", "user1", "hola", True, "programmer")
check("an omp-bound turn goes to the Programmer without asking opencode",
      _went == [cloud5["chat_id"]] and _ready_asked == [] and cloud5["backend"] == "opencode",
      (_went, _ready_asked, cloud5.get("backend")))
A.PROGRAMMER_OMP_ONLY = False
_went.clear()
cloud6 = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:cloud6", "2026-09-02", None, "programmer")
cloud6["force_engine"] = "go"
try:
    A._turn_attempt(cloud6, "http://nanobot.invalid", "user1", "hola", True, "programmer")
except Exception:
    pass
check("without omp-only, opencode's readiness is still asked (it may take the turn)",
      len(_ready_asked) == 1, _ready_asked)
A._opencode_ready, A._turn_attempt_opencode = _saved_ready, _saved_attempt_oc
A.PROGRAMMER_OMP_ONLY = False
A.PROGRAMMER_CLOUD_OMP_MODEL = ""

print("\na follow-up is told what is new, and its own answer is not")
A._turn_emit = lambda t, ev: emitted.append(ev)
FDAY, FCONV = "2026-09-03", 1788400000000


def said(role, text, **extra):
    A.time.sleep(0.01)
    A.append_user_history(LOGIN, {"role": role, "text": text, "ts": int(A.time.time() * 1000), "conv": FCONV,
                                  **extra}, FDAY, "programmer")
    A.time.sleep(0.01)


def ask(text, frames=GOOD, before_filing=lambda: None):
    """One turn from the message to the filed reply; what omp was sent."""
    said("user", text)
    t = A._turn_new(LOGIN, f"homeweb:{LOGIN}:{FDAY}:dev:{FCONV}", FDAY, FCONV, "programmer")
    t["backend"] = "opencode"
    A._omp_health.clear()
    A.requests = Fake(frames)
    A._turn_attempt_opencode(t, A._compose_turn_content(LOGIN, text, [], [], "programmer", conv=FCONV))
    before_filing()
    A._turn_deliver(t)
    A.time.sleep(0.01)
    return A.requests.to("/v1/turn")[0]["json"]["text"]


first = ask("make the shadows softer")
check("the first message has nothing to hand over", "[Handover]" not in first, first[:200])
second = ask("and the reflections?")
check("the next one does not open with its own answer as somebody else's work",
      "[Handover]" not in second and "Delivered in this" not in second and "Fixed it" not in second, second[-400:])
third = ask("fine, commit it", before_filing=lambda: (said("user", "a queued one"),
                                                      said("bot", "The icon is ready.", ev="ev-dlg")))
fourth = ask("a queued one")
check("what another Alfred delivered while it worked is news, and nothing else is",
      "The icon is ready." in fourth and "[Handover]" not in fourth and "Fixed it" not in fourth
      and fourth.count("a queued one") == 1, fourth[:900])
A._opencode_seen_forget(f"{LOGIN}:{FCONV}:omp")
check("an engine whose turn was stopped as stuck is still handed the whole conversation",
      "[Handover]" in (again := ask("try again")) and "Fixed it" in again and "softer" in again, again[-800:])
A.PROGRAMMER_CLOUD_OMP_MODEL, A.OPENCODE_LOCAL_FIRST = "anthropic/claude-haiku-5-5", False
check("and so is the other engine, the first time it takes the conversation",
      "[Handover]" in (other_engine := ask("now you")) and "try again" in other_engine, other_engine[-800:])
A.PROGRAMMER_CLOUD_OMP_MODEL, A.OPENCODE_LOCAL_FIRST = "", True

print("\none persona: the harness's own")
old = A._persona_default("programmer")
A.init_persona_db()
A._persona_override_set(LOGIN, "programmer", "Metric units.")
composed = A._compose_turn_content(LOGIN, "hi", [], [], "programmer", conv=FCONV)
bare = A._without_persona(composed, "programmer")
check("the assistant's persona is in the message, for when nanobot answers", old and old in composed)
check("and leaves it on omp, with the person's own settings and the button rules kept",
      old not in bare and "read_file" not in bare and "Metric units." in bare and ":::ask" in bare
      and bare.startswith("[[[") and bare.endswith("hi"), bare[:300])
pics = A._without_persona([{"type": "text", "text": composed}, {"type": "image_url", "image_url": {"url": "x"}}],
                          "programmer")
check("with a photo beside it too", old not in pics[0]["text"] and pics[1]["type"] == "image_url", pics[1:])
A._persona_override_set(LOGIN, "programmer", "")

print("\nphotos, and something said while it works")
PNG = {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGk="}}
with_photo = [{"type": "text", "text": "what is wrong here?"}, PNG]
def turned(content):
    t = A._turn_new(LOGIN, f"homeweb:{LOGIN}:{FDAY}:dev:{FCONV}", FDAY, FCONV, "programmer")
    t["backend"] = "opencode"
    A._omp_health.clear()
    A.requests = Fake(GOOD)
    out = A._turn_attempt_opencode(t, content)
    return t, out, A.requests.to("/v1/turn")[0]["json"]
t, out, sent = turned(with_photo)
check("the local model cannot see: it is told there is a photo, in text",
      out == (None, False) and isinstance(sent["text"], str) and "attached 1 photo" in sent["text"]
      and "images" not in sent and "base64" not in sent["text"], sent)
A.PROGRAMMER_CLOUD_OMP_MODEL, A.OPENCODE_LOCAL_FIRST = "anthropic/claude-haiku-5-5", False
t, out, sent = turned(with_photo)
check("the cloud model is given the photo itself",
      sent.get("images") == [{"mimeType": "image/png", "data": "aGk="}] and sent["text"].endswith("what is wrong here?"),
      sent)

client = A.app.test_client()
with client.session_transaction() as s:
    s["user"], s["csrf_token"] = LOGIN, "tok"
def queue(content, ok=True, **extra):
    fake = Fake()
    real_post = fake.post
    fake.post = lambda url, **kw: (real_post(url, **kw), FakeResp(payload={"ok": ok}))[1]
    A.requests = fake
    r = client.post("/chat/queue", headers={"X-CSRF-Token": "tok"},
                    json={"content": content, "date": FDAY, "conv": FCONV, "space": "programmer", **extra})
    return r.get_json(), [kw["json"] for kw in fake.to("/v1/steer")]
for other in A._turns.values():
    other["done"] = other is not t
real_day, real_conv_day = A._writing_day, A._conversation_day
A._writing_day = lambda d=None: FDAY
A._conversation_day = lambda *a, **k: FDAY
out, sent = queue("use tabs", images=["data:image/png;base64,aGk="])
check("said while it works, it reaches the running turn and not the queue",
      out.get("steered") and out["queued"] == [] and sent and sent[0]["text"] == "use tabs"
      and sent[0]["key"] == t["oc_key"] and sent[0]["images"], (out, sent))
check("  and it is stamped as said by the person: an approval may come this way", out["steered"].get("typed", 0) > 10 ** 12, out)
check("and is in the conversation",
      any(m["role"] == "user" and m["text"] == "use tabs" for m in A.load_user_history(LOGIN, FDAY, "programmer")))
out, sent = queue("and spaces", ok=False)
check("a turn that is just over: it waits in the queue as before",
      not out.get("steered") and len(out["queued"]) == 1 and sent, (out, sent))
out, sent = queue("third")
check("what comes behind something waiting does not jump it", not sent and len(out["queued"]) == 2, (out, sent))
A._queues.clear()
t["harness"] = "opencode"
out, sent = queue("on the other harness")
check("nor is a turn on opencode steered", not sent and len(out["queued"]) == 1, (out, sent))
A._queues.clear()
A._writing_day, A._conversation_day = real_day, real_conv_day
A.PROGRAMMER_CLOUD_OMP_MODEL, A.OPENCODE_LOCAL_FIRST = "", True

print("\nwhat a turn did stays with its answer")
LONG = "\n".join(f"[{n}/400] Building CXX object shadow_{n}.o" for n in range(400)) + "\nerror: no member 'bias'"
WORKED = [
    {"type": "tool", "id": "w0", "name": "todo", "args": {"op": "init", "list": []}},
    {"type": "result", "id": "w0", "name": "todo", "error": False, "output": "Remaining items (2)", "todo": [
        {"content": "Soften the shadows", "status": "completed"}, {"content": "Old idea", "status": "abandoned"},
        {"content": "Build", "status": "in_progress"}]},
    {"type": "thinking", "delta": "The bias is "}, {"type": "thinking", "delta": "too big."},
    {"type": "tool", "id": "w1", "name": "edit", "args": {"input": "@@:open src/a.cpp\n@@:find\nx"}},
    {"type": "result", "id": "w1", "name": "edit", "error": False, "output": "[src/a.cpp]\n1:int f(){",
     "edits": [{"path": "engine/src/a.cpp", "op": "update", "diff": "-1|int f(){return 1;}\n+1|int f(){\n+2|}\n 2|int g();"}]},
    {"type": "tool", "id": "w2", "name": "write", "args": {"path": "b.h", "content": "#pragma once\nint f();\n"}},
    {"type": "result", "id": "w2", "name": "write", "error": False, "output": "Successfully wrote 22 bytes",
     "edits": [{"path": "engine/b.h", "op": "write"}]},
    {"type": "tool", "id": "w3", "name": "bash", "args": {"command": "cd /w/engine && cmake --build build"}},
    {"type": "progress", "id": "w3", "output": "[1/400] Building"},
    {"type": "progress", "id": "w3", "output": "[1/400] Building\n[2/400] Building"},
    {"type": "result", "id": "w3", "name": "bash", "error": True, "output": LONG},
    {"type": "text", "delta": "The shadows are softer."},
    {"type": "end", "status": "completed"},
]
A._turn_emit = real_emit


def worked(frames, stopped=False):
    t = A._turn_new(LOGIN, f"homeweb:{LOGIN}:{FDAY}:dev:{FCONV}", FDAY, FCONV, "programmer")
    t["backend"] = "opencode"
    A._omp_health.clear()
    A.requests = Fake(frames)
    A._turn_attempt_opencode(t, "soften them")
    t["cancelled"] = stopped
    A._turn_deliver(t)
    return t, A.load_user_history(LOGIN, FDAY, "programmer")[-1]


t, filed = worked(WORKED)
seen = [e["step"] for e in t["events"] if "step" in e]
plans = [s for s in seen if s["type"] == "plan"]
check("its to-do list is the plan card, live and in the history",
      plans and plans[-1]["steps"] == ["Soften the shadows", "Build"] and plans[-1]["done"] == {"1": ""}
      and plans[-1]["running"] == 2 and filed.get("plan") == plans[-1]
      and not any(s.get("name") == "todo" for s in seen), plans)
live = [s for s in seen if s["type"] == "progress"]
check("a command's output arrives while it runs, and only the newest look is replayed",
      live and [bool(s.get("output")) for s in live].count(True) == 1, live)
res = {s["id"]: s for s in seen if s["type"] == "result"}
check("an edit carries its diff, and how much it changed",
      res["w1"]["edits"][0]["diff"].startswith("-1|int f()") and res["w1"]["summary"] == "+2 −1", res["w1"])
check("a file written whole shows what was written",
      res["w2"]["edits"][0]["diff"] == "+1|#pragma once\n+2|int f();", res["w2"])
check("a long response says there is more, without sending it", res["w3"]["more"] is True
      and "full" not in res["w3"] and len(res["w3"]["output"]) < 1600 and "no member" in res["w3"]["output"], res["w3"])
work = filed.get("work") or {}
check("the reply is filed with a summary: steps and changed files, no contents",
      work.get("steps") == 3 and work.get("harness") == "omp" and work.get("files") == [
          {"path": "engine/src/a.cpp", "add": 2, "del": 1, "op": "update"},
          {"path": "engine/b.h", "add": 2, "del": 0, "op": "write"}], work)
check("and the page is told the same as the turn ends", {"work": work} in t["events"])
A._turns.clear()                                     # as after a restart
got = client.get(f"/chat/work/{work.get('id')}").get_json()["steps"]
check("every step can be opened later, notes in one piece",
      [s["type"] for s in got] == ["note", "tool", "result", "tool", "result", "tool", "result"]
      and got[0]["text"] == "The bias is too big." and got[-1]["output"] == LONG
      and got[5]["command"].endswith("cmake --build build"), got)
one = client.get(f"/chat/work/{work.get('id')}?step=w3").get_json()["steps"]
check("or one of them", [s["type"] for s in one] == ["tool", "result"], one)
with client.session_transaction() as s:
    s["user"] = "999000222"
check("nobody else's", client.get(f"/chat/work/{work.get('id')}").status_code == 404)
with client.session_transaction() as s:
    s["user"] = LOGIN
check("nor a path", client.get("/chat/work/..%2f..%2fusers").status_code == 404)
check("the conversation's days are what they were",
      "work" not in A._history_day_stems(LOGIN, space="programmer"))

t, filed = worked([f for f in WORKED if f["type"] != "text"], stopped=True)
check("a turn stopped before it said anything still shows what it changed",
      filed.get("interrupted") and filed["text"] == A.t_for(LOGIN, "chat.work.stopped")
      and (filed.get("work") or {}).get("id") == t["id"] and len(filed["work"]["files"]) == 2, filed)
A.WORK_MAX, was = 500, A.WORK_MAX
t, filed = worked(WORKED[:-2] + [{"type": "text", "delta": "Softer again, with less kept."}, WORKED[-1]])
got = client.get(f"/chat/work/{filed['work']['id']}").get_json()["steps"]
check("past the limit a step keeps its line and loses its text",
      got[-1]["id"] == "w3" and "output" not in got[-1] and got[-1]["summary"], got[-1])
A.WORK_MAX = was
A.WORK_KEEP, was = 1, A.WORK_KEEP
A.time.sleep(0.02)
t, filed = worked(WORKED[:-2] + [{"type": "text", "delta": "And once more."}, WORKED[-1]])
check("and the oldest turns' records go first", os.listdir(A._work_dir(LOGIN)) == [f"{filed['work']['id']}.json"],
      os.listdir(A._work_dir(LOGIN)))
A.WORK_KEEP = was
page = open(os.path.join(dst, "templates", "chat.html"), encoding="utf-8").read()
check("the page draws it from the history and at the end of a turn",
      page.count("workBubble(work)") == 3 and page.count("filesCard(work)") == 3, page.count("workBubble(work)"))

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} FAILED: " + ", ".join(failures))
    sys.exit(1)
print("all checks passed")
