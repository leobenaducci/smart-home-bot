"""The Programmer profession, routed to opencode instead of the assistant.

Run: python local/test_opencode_programmer.py   (needs Flask; skips loudly without it)

Every other space is a nanobot turn. This one cannot be: `opencode serve` is an
agent server, not a gateway -- no /v1/chat/completions, and its `tools:` field
switches its own tools on and off rather than accepting ours. So the seam is a
whole second way of running a turn, and these are the parts of it that fail
silently if they are wrong:

- **The delta shape.** `message.part.delta` carries increments;
  `message.part.updated` carries a snapshot, and the *first* snapshot of a turn
  is the user's own message echoed back. Streaming those would print the
  question into the answer and then repeat the reply with every chunk. Measured
  against opencode 1.18.25 before the code was written.
- **The session filter.** `/event` is a *global* stream: every session on that
  server shares it. Without filtering, two people in the Programmer at once
  each receive the other's answer.
- **Which id names the directory.** The broker's checkout directories are keyed
  on the member id (`user1`), not the login the session carries and not the
  folder the share uses. A directory built from the wrong one is not an error;
  it is a session working somewhere that does not exist.
- **Falling back.** A household that has not switched `cloud.opencode` on must
  get the ordinary nanobot Programmer, not a broken space.
"""
import json
import os
import pathlib
import shutil
import sys
import tempfile
import time

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-opencode-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
# The catalogue the image ships beside the app: without it `t_for` answers with
# the key, and a message that should name when Go is back names nothing.
_repo_i18n = os.path.join(SRC, "..", "..", "..", "i18n")
if not os.path.isdir(os.path.join(dst, "i18n")) and os.path.isdir(_repo_i18n):
    shutil.copytree(_repo_i18n, os.path.join(dst, "i18n"))
os.chdir(dst)

# Before `import app`: OPENCODE_URL and friends are read at module level, and
# a suite that sets them afterwards is testing the defaults while believing it
# is testing the feature. The packaging suites learned this the expensive way.
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32,
                  DEBUG_API_KEY="d" * 32,
                  # One server per member, and user2 deliberately has none:
                  # a member without their own opencode must not be served by
                  # somebody else's.
                  OPENCODE_SERVERS="user1=http://127.0.0.1:4096",
                  OPENCODE_WORKSPACE_ROOT="/state/nanobot-code-workspace")

# The login is a number and the member id is not -- that is the whole point of
# the third check below, so the fixture has to make them differ.
LOGIN = "999000111"
MEMBER = "user1"
# A second household member, who the opencode server is *not* configured for.
OTHER_LOGIN = "999000222"
OTHER_MEMBER = "user2"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write(json.dumps([{"username": LOGIN, "member": MEMBER, "nanobot_id": 2},
                        {"username": OTHER_LOGIN, "member": OTHER_MEMBER,
                         "nanobot_id": 3}]))

sys.path.insert(0, dst)
import app as A  # noqa: E402

BASE = "http://127.0.0.1:4096"
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


# --- fakes -------------------------------------------------------------------

class FakeResp:
    def __init__(self, ok=True, status=200, payload=None, lines=None):
        self.ok, self.status_code = ok, status
        self._payload, self._lines = payload or {}, lines or []
        self.closed = False

    def json(self):
        return self._payload

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_lines(self):
        for ln in self._lines:
            if self.closed:
                return
            yield ln

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class Recorder:
    """Stands in for `requests`, remembering what was asked of it."""

    def __init__(self, get=None, post=None):
        self.gets, self.posts = [], []
        self._get, self._post = get, post

    def get(self, url, **kw):
        self.gets.append((url, kw))
        return self._get(url, kw) if callable(self._get) else FakeResp()

    def post(self, url, **kw):
        self.posts.append((url, kw))
        return self._post(url, kw) if callable(self._post) else FakeResp()


def sse(events):
    return [b"data: " + json.dumps(e).encode() for e in events]


def a_turn(space="programmer"):
    return A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:dev", "2026-09-02",
                       None, space)


# --- is this space on opencode at all ----------------------------------------

print("the switch is the URL, the space, and *who is asking*")
check("the Programmer is", A._opencode_on("programmer"))
check("no other profession is", not A._opencode_on("teacher")
      and not A._opencode_on("designer") and not A._opencode_on("doctor"))
check("nor the ordinary chat", not A._opencode_on(None)
      and not A._opencode_on(""))

_saved_servers = A.OPENCODE_SERVERS
A.OPENCODE_SERVERS = {}
check("and with no opencode configured, nothing is -- the space falls back "
      "to the assistant", not A._opencode_on("programmer"))
A.OPENCODE_SERVERS = _saved_servers

# The one that would not fail, and would not look like anything. opencode holds
# a single MCP token, the profession spaces are open to every member, and a
# second member's turn would run in their own checkout while `list_projects`
# answered with the first member's projects and `save_text` wrote into the first
# member's folder on the share.
check("the member opencode is configured for goes there",
      A._opencode_on("programmer", LOGIN))
check("and anybody else stays on the assistant",
      not A._opencode_on("programmer", OTHER_LOGIN),
      "one opencode server holds one member's credentials")
check("including somebody with no account at all",
      not A._opencode_on("programmer", "nobody"))

check("each member is answered by their own server and no other",
      A._opencode_url(LOGIN) == "http://127.0.0.1:4096"
      and A._opencode_url(OTHER_LOGIN) == "",
      "a server holding one member's token must never answer for another")

# Two members, two servers: the map is what makes that expressible.
A.OPENCODE_SERVERS = {"user1": "http://127.0.0.1:4096",
                      "user2": "http://127.0.0.1:4097"}
check("with a server each, both are routed",
      A._opencode_on("programmer", LOGIN)
      and A._opencode_on("programmer", OTHER_LOGIN))
check("and each to their own",
      A._opencode_url(LOGIN).endswith(":4096")
      and A._opencode_url(OTHER_LOGIN).endswith(":4097"),
      (A._opencode_url(LOGIN), A._opencode_url(OTHER_LOGIN)))
A.OPENCODE_SERVERS = _saved_servers

print("\nthe map is parsed from one environment variable")
check("  pairs become a mapping",
      A._opencode_servers.__doc__ is not None)
import os as _os
_os.environ["OPENCODE_SERVERS"] = "user1=http://a:1, user2=http://b:2 ,"
check("  whitespace and a trailing comma are tolerated",
      A._opencode_servers() == {"user1": "http://a:1", "user2": "http://b:2"},
      A._opencode_servers())
_os.environ["OPENCODE_SERVERS"] = ""
check("  and empty is nobody, not everybody", A._opencode_servers() == {})
_os.environ["OPENCODE_SERVERS"] = "user1=http://127.0.0.1:4096"


# --- which of the three ids names the checkout -------------------------------

print("\nthe working directory is named by the member id, not the login")
d = A._opencode_directory(LOGIN)
check("it ends in the member id", d.endswith("/" + MEMBER), d)
check("and not in the login the session carries", LOGIN not in d, d)
check("it is under the broker's workspace",
      d == "/state/nanobot-code-workspace/user1", d)
check("somebody with no account gets nothing rather than a guessed path",
      A._opencode_directory("nobody") == "")

_saved_root = A.OPENCODE_WORKSPACE_ROOT
A.OPENCODE_WORKSPACE_ROOT = ""
check("and with no workspace configured, the session names no directory",
      A._opencode_directory(LOGIN) == "")
A.OPENCODE_WORKSPACE_ROOT = _saved_root


# --- the session per conversation --------------------------------------------

print("\none opencode session per conversation, made once and reused")
rec = Recorder(get=lambda u, kw: FakeResp(ok=True, payload={"id": "ses_A"}),
               post=lambda u, kw: FakeResp(payload={"id": "ses_A"}))
A.requests = rec
first = A._opencode_session(BASE, "chat-1", "/state/nanobot-code-workspace/user1")
check("a new conversation gets a session", first == "ses_A", first)
check("created with the working directory",
      any("directory" in (kw.get("params") or {}) for _, kw in rec.posts),
      rec.posts)

posts_before = len(rec.posts)
again = A._opencode_session(BASE, "chat-1", "/state/nanobot-code-workspace/user1")
check("asking again reuses it", again == "ses_A")
check("and does not make a second one", len(rec.posts) == posts_before,
      f"{len(rec.posts)} posts, was {posts_before}")

# A session opencode has forgotten: the person is holding a chat that looks
# continuous, and a 404 from a server they have never heard of is not an answer.
rec2 = Recorder(get=lambda u, kw: FakeResp(ok=False, status=404),
                post=lambda u, kw: FakeResp(payload={"id": "ses_B"}))
A.requests = rec2
replaced = A._opencode_session(BASE, "chat-1",
                              "/state/nanobot-code-workspace/user1")
check("a session opencode has forgotten is replaced", replaced == "ses_B",
      replaced)

# The directory is asked for, not assumed. v1's stream is scoped to it, so
# listening on one directory for a session living in another is 310s of
# silence -- a hang that reads as a long think rather than as a mistake.
rec2b = Recorder(get=lambda u, kw: FakeResp(ok=True, payload={"id": "ses_B"}),
                 post=lambda u, kw: FakeResp(payload={"id": "ses_D"}))
A.requests = rec2b
moved = A._opencode_session(BASE, "chat-1", "/state/somewhere-else/user1")
check("a session made in another directory is not reused", moved == "ses_D",
      moved)
# Put the conversation back where the checks below expect it.
A.requests = Recorder(get=lambda u, kw: FakeResp(ok=False, status=404),
                      post=lambda u, kw: FakeResp(payload={"id": "ses_B"}))
A._opencode_session(BASE, "chat-1", "/state/nanobot-code-workspace/user1")

# Unreachable is not forgotten. Making a second session because the server
# blinked would split one conversation in two and lose the first half.
def _boom(u, kw):
    raise OSError("connection refused")


rec3 = Recorder(get=_boom, post=lambda u, kw: FakeResp(payload={"id": "ses_C"}))
A.requests = rec3
kept = A._opencode_session(BASE, "chat-1", "/state/nanobot-code-workspace/user1")
check("but an unreachable server does not start a second conversation",
      kept == "ses_B" and not rec3.posts, f"{kept}, posts={rec3.posts}")


# --- the stream ---------------------------------------------------------------

print("\nthe answer is streamed from deltas, and only from deltas")
SID = "ses_A"
events = [
    # The user's own message, echoed back as a snapshot. Streaming this is the
    # bug this check exists for.
    {"type": "message.part.updated", "properties": {
        "sessionID": SID, "part": {"id": "prt_echo", "type": "text",
                                   "text": "what is broken?"}}},
    # The model thinking. Announced as `reasoning`, and then its deltas carry
    # `field: "text"` like everything else -- which is exactly how "El usuario
    # quiere que agregue dark mode al proyecto" reached a household's chat.
    # Measured against a live server: the announcement comes first, the deltas
    # carry only a partID, and nothing in the delta says what kind of part it
    # belongs to.
    {"type": "message.part.updated", "properties": {
        "sessionID": SID, "part": {"id": "prt_think", "type": "reasoning"}}},
    {"type": "message.part.delta", "properties": {
        "sessionID": SID, "partID": "prt_think", "field": "text",
        "delta": "El usuario quiere que agregue dark mode al proyecto."}},
    # The answer itself.
    {"type": "message.part.updated", "properties": {
        "sessionID": SID, "part": {"id": "prt_say", "type": "text"}}},
    {"type": "message.part.delta", "properties": {
        "sessionID": SID, "partID": "prt_say", "field": "text", "delta": "The "}},
    {"type": "message.part.delta", "properties": {
        "sessionID": SID, "partID": "prt_say", "field": "text", "delta": "worker "}},
    # Another session on the same server: /event is global.
    {"type": "message.part.delta", "properties": {
        "sessionID": "ses_SOMEBODY_ELSE", "partID": "prt_say", "field": "text",
        "delta": "SOMEBODY ELSE'S ANSWER"}},
    # A non-text field on our own answer part.
    {"type": "message.part.delta", "properties": {
        "sessionID": SID, "partID": "prt_say", "field": "reasoning",
        "delta": "(thinking)"}},
    {"type": "message.part.delta", "properties": {
        "sessionID": SID, "partID": "prt_say", "field": "text", "delta": "died."}},
    # The full snapshot opencode sends at the end.
    {"type": "message.part.updated", "properties": {
        "sessionID": SID, "part": {"id": "prt_say", "type": "text",
                                   "text": "The worker died."}}},
    {"type": "session.idle", "properties": {"sessionID": SID}},
    # Never read: the loop stops at idle, and the stream stays open for others.
    {"type": "message.part.delta", "properties": {
        "sessionID": SID, "partID": "prt_say", "field": "text",
        "delta": " AFTER IDLE"}},
]
A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": SID})
                       if "/session/" in u and "/event" not in u
                       else FakeResp(lines=sse(events))),
    post=lambda u, kw: FakeResp(payload={"id": SID}))

turn = a_turn()
err, retry = A._turn_attempt_opencode(turn, "what is broken?")
check("it runs without error", err is None, err)
check("the text is the deltas, in order", turn["text"] == "The worker died.",
      repr(turn["text"]))
check("the user's own message is not echoed into the answer",
      "what is broken?" not in turn["text"], repr(turn["text"]))
check("the final snapshot does not repeat the answer",
      turn["text"].count("The worker died.") == 1, repr(turn["text"]))
check("another session's answer is not delivered here",
      "SOMEBODY ELSE" not in turn["text"], repr(turn["text"]))
check("a non-text field is not streamed as text",
      "thinking" not in turn["text"], repr(turn["text"]))
check("nothing after session.idle is read",
      "AFTER IDLE" not in turn["text"], repr(turn["text"]))
# Not decoration: v1's /event holds an unscoped connection open and sends
# nothing at all, which reads as a model thinking rather than as a mistake.
_dirs = [kw.get("params", {}).get("directory")
         for u, kw in A.requests.gets if u.endswith("/event")]
check("the v1 stream is scoped to the session's directory",
      _dirs == [A._opencode_directory(LOGIN)], _dirs)

check("the page was given the same text it accumulated",
      "".join(e["text"] for e in turn["events"] if "text" in e)
      == turn["text"], turn["events"])


print("\nfailures are reported, not swallowed")
A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": SID})
                       if "/session/" in u and "/event" not in u
                       else FakeResp(lines=sse([
                           {"type": "session.error", "properties": {
                               "sessionID": SID,
                               "error": {"message": "model is disabled"}}}]))),
    post=lambda u, kw: FakeResp(payload={"id": SID}))
turn = a_turn()
err, retry = A._turn_attempt_opencode(turn, "hello")
check("a session error becomes the turn's error",
      err and "model is disabled" in err, err)

A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": SID})
                       if "/session/" in u and "/event" not in u
                       else FakeResp(ok=False, status=503)),
    post=lambda u, kw: FakeResp(payload={"id": SID}))
turn = a_turn()
err, retry = A._turn_attempt_opencode(turn, "hello")
check("an unreachable event stream is retryable", err and retry, (err, retry))

A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": SID})
                       if "/session/" in u and "/event" not in u
                       else FakeResp(lines=sse([]))),
    post=lambda u, kw: FakeResp(ok=False, status=400))
turn = a_turn()
err, retry = A._turn_attempt_opencode(turn, "hello")
check("a refused prompt is not retried -- 400 is the same 400 next time",
      err and not retry, (err, retry))


print("\nthe space only moves once opencode can answer as Alfred")
# opencode accepts `agent: "alfred-programmer"` with a 204 even when it has no
# such agent, and answers as its own `build` agent instead. Nothing errors --
# the Programmer just quietly becomes somebody else, in another voice, with
# another prompt. So the switch is checked rather than assumed, which is also
# what lets the routing ship before the persona does.
A._OPENCODE_READY.clear()
A.requests = Recorder(get=lambda u, kw: FakeResp(
    payload=[{"name": "build"}, {"name": "plan"}]))
check("with no such agent installed, the space stays on the assistant",
      not A._opencode_ready("http://127.0.0.1:4096"))

A._OPENCODE_READY.clear()
A.requests = Recorder(get=lambda u, kw: FakeResp(
    payload=[{"name": "build"}, {"name": "alfred-programmer"}]))
check("once the agent is there, it moves",
      A._opencode_ready("http://127.0.0.1:4096"))

A._OPENCODE_READY.clear()
A.requests = Recorder(get=_boom)
check("and an unreachable opencode is a fallback, not an error",
      not A._opencode_ready("http://127.0.0.1:4096"))

# Cheap enough to sit on every turn: asked once, then cached.
A._OPENCODE_READY.clear()
rec_ready = Recorder(get=lambda u, kw: FakeResp(
    payload=[{"name": "alfred-programmer"}]))
A.requests = rec_ready
for _ in range(3):
    A._opencode_ready("http://127.0.0.1:4096")
check("the check is cached rather than paid for on every turn",
      len(rec_ready.gets) == 1, f"{len(rec_ready.gets)} calls")


print("\na cancel reaches opencode, not just the socket")
# Closing the stream only stops this side reading: /event is global, so
# opencode carries on, burning a turn on an answer nobody will see and holding
# the session busy against the next question.
conn = A._opencode_conn()
conn.execute("INSERT OR REPLACE INTO sessions (chat_id, session_id, directory,"
             " created) VALUES (?,?,?,?)", ("chat-cancel", "ses_Z", "", 0))
conn.commit()
conn.close()
rec4 = Recorder()
A.requests = rec4
A._opencode_abort(BASE, "chat-cancel")
check("abort is posted for the session",
      any(u.endswith("/session/ses_Z/abort") for u, _ in rec4.posts),
      rec4.posts)

# Which side is told to stop is recorded on the turn, not decided again. The
# readiness check is cached and can flip between a turn starting and somebody
# pressing Stop, and a cancel that asked again could abort an opencode session
# for a turn nanobot is running.
turn = a_turn()
check("a turn says who answered it, from the start",
      turn.get("backend") == "nanobot", turn.get("backend"))

rec5 = Recorder()
A.requests = rec5
A._opencode_abort(BASE, "a-chat-that-never-ran")
check("and nothing is posted for a chat with no session", not rec5.posts,
      rec5.posts)


# --- v2 ----------------------------------------------------------------------

print("\nv2 is OpenCode 2: a different program, not a different spelling")
_saved_api, _saved_pw = A.OPENCODE_API, A.OPENCODE_PASSWORD
A.OPENCODE_API, A.OPENCODE_PASSWORD = "v2", "pw"

# The same chat_id as above, which already has a session -- made on v1, so it
# carries no agent, because v1 names the agent on every prompt instead. Reusing
# it here would answer as opencode's own `build` persona and say so nowhere,
# which is the failure `_opencode_ready` exists to prevent.
V2SID = "ses_v2"
OTHER = "ses_somebody_else"


def ev(kind, **data):
    return {"type": kind, "data": data}


# The shapes measured against OpenCode 2.1.3 (2026-10-28), in that order.
v2_events = [
    ev("server.connected"),
    ev("session.execution.started", sessionID=V2SID),
    # Somebody else's turn on the same server: /api/event is global.
    ev("session.text.delta", sessionID=OTHER, assistantMessageID="m0", ordinal=0,
       delta="NOT YOURS"),
    ev("session.reasoning.delta", sessionID=V2SID, assistantMessageID="m1",
       ordinal=0, delta="thinking out loud"),
    ev("session.text.delta", sessionID=V2SID, assistantMessageID="m1", ordinal=1,
       delta="I'll look."),
    ev("session.tool.input.started", sessionID=V2SID, id="t1", name="execute"),
    ev("session.tool.called", sessionID=V2SID, id="t1",
       input={"code": "return await tools.alfred.list_projects()"}),
    ev("session.tool.progress", sessionID=V2SID, id="t1",
       metadata={"toolCalls": [{"tool": "alfred.list_projects", "status": "running"}]}),
    ev("session.tool.progress", sessionID=V2SID, id="t1",
       metadata={"toolCalls": [{"tool": "alfred.list_projects", "status": "completed"}]}),
    ev("session.tool.success", sessionID=V2SID, id="t1",
       content=[{"type": "text", "text": "{}"}]),
    ev("session.text.delta", sessionID=V2SID, assistantMessageID="m2", ordinal=0,
       delta="The worker"),
    ev("session.text.delta", sessionID=V2SID, assistantMessageID="m2", ordinal=0,
       delta=" died."),
    ev("session.execution.succeeded", sessionID=V2SID),
    # Never read: the loop stops when the run does.
    ev("session.text.delta", sessionID=V2SID, assistantMessageID="m3", ordinal=0,
       delta="AFTER THE END"),
]

# Order matters the other way round from 1.18's /api: OpenCode 2's /api/event
# is global and answers at once, so it is opened first and the prompt posted
# into it -- posting first could lose the opening of the answer.
order = []


def v2_get(u, kw):
    order.append("get:" + ("event" if u.endswith("/api/event") else "other"))
    if u.endswith("/api/event"):
        return FakeResp(lines=sse(v2_events))
    return FakeResp(ok=True, payload={"data": {"id": V2SID}})


def v2_post(u, kw):
    order.append("post:" + ("prompt" if u.endswith("/prompt") else "session"))
    return FakeResp(payload={"data": {"id": V2SID}})


rec_v2 = Recorder(get=v2_get, post=v2_post)
A.requests = rec_v2
turn = a_turn()
err, retry = A._turn_attempt_opencode(turn, "what is broken?")
check("it runs without error", err is None, err)
check("the event stream is opened before the prompt is posted",
      order.index("get:event") < order.index("post:prompt"), order)
check("the answer is streamed from the deltas, a new message a new paragraph",
      turn["text"] == "I'll look.\n\nThe worker died.", repr(turn["text"]))
check("reasoning is not delivered as the answer",
      "thinking out loud" not in turn["text"], repr(turn["text"]))
check("another session's text is not delivered",
      "NOT YOURS" not in turn["text"], repr(turn["text"]))
check("nothing after the run ends is read",
      "AFTER THE END" not in turn["text"], repr(turn["text"]))
_steps = [e["step"]["name"] for e in turn["events"]
          if "step" in e and e["step"]["type"] == "tool"]
check("a household tool shows by its own name, and `execute` not at all",
      _steps == ["list_projects"], _steps)

_prompts = [(u, kw) for u, kw in rec_v2.posts if u.endswith("/prompt")]
check("v2 prompts with {text} and no agent -- the session holds it",
      _prompts and all(u.endswith("/api/session/" + V2SID + "/prompt")
                       and kw.get("json") == {"text": "what is broken?"}
                       for u, kw in _prompts), rec_v2.posts)
_made = [(u, kw) for u, kw in rec_v2.posts if u.endswith("/api/session")]
check("a session made on v1 is not reused on v2", len(_made) == 1, rec_v2.posts)
check("and the new one carries the agent, since v2's prompt cannot",
      _made and _made[0][1].get("json", {}).get("agent") == A.OPENCODE_AGENT,
      _made)
check("every request carries the password",
      all(kw.get("auth") == ("opencode", "pw")
          for _, kw in rec_v2.gets + rec_v2.posts),
      [(u, kw.get("auth")) for u, kw in rec_v2.gets + rec_v2.posts])


def run_v2(events, chat="homeweb:999000111:2026-09-02:dev"):
    A.requests = Recorder(
        get=lambda u, kw: (FakeResp(lines=sse(events)) if u.endswith("/api/event")
                           else FakeResp(ok=True, payload={"data": {"id": V2SID}})),
        post=lambda u, kw: FakeResp(payload={"data": {"id": V2SID}}))
    t = A._turn_new(LOGIN, chat, "2026-09-02", None, "programmer")
    return t, A._turn_attempt_opencode(t, "go")


print("\neach step says what it is working on")
_t, (err, _r) = run_v2([
    ev("session.execution.started", sessionID=V2SID),
    ev("session.tool.input.started", sessionID=V2SID, id="r1", name="read"),
    ev("session.tool.called", sessionID=V2SID, id="r1",
       input={"filePath": "/mnt/data/work/smart-home-bot/deploy/deploy.py", "offset": 10}),
    ev("session.tool.success", sessionID=V2SID, id="r1",
       content=[{"type": "text", "text": "line\n" * 240}]),
    ev("session.reasoning.delta", sessionID=V2SID, assistantMessageID="m5", ordinal=0,
       delta="Now I see how the "),
    ev("session.reasoning.delta", sessionID=V2SID, assistantMessageID="m5", ordinal=0,
       delta="deployer works."),
    ev("session.tool.input.started", sessionID=V2SID, id="b1", name="shell"),
    ev("session.tool.called", sessionID=V2SID, id="b1",
       input={"command": "cd /mnt/data/work/smart-home-bot && pytest -q tests/\necho done",
              "workdir": "/mnt/data/work"}),
    ev("session.tool.success", sessionID=V2SID, id="b1", metadata={"exit": 1},
       content=[{"type": "text", "text": "x" * 3000 + "\nFAILED tests/test_a.py::test_b\n"
                 "1 failed, 11 passed in 3.10s\ndone\n"}]),
    ev("session.tool.input.started", sessionID=V2SID, id="e1", name="edit"),
    ev("session.tool.called", sessionID=V2SID, id="e1",
       input={"filePath": "app.py", "oldString": "SECRET OLD", "newString": "SECRET NEW"}),
    ev("session.tool.input.started", sessionID=V2SID, id="d1", name="todowrite"),
    ev("session.tool.called", sessionID=V2SID, id="d1", input={"todos": [
        {"content": "Read the deployer", "status": "completed"},
        {"content": "Add the test", "status": "in_progress"},
        {"content": "Run it", "status": "pending"}]}),
    ev("session.tool.input.started", sessionID=V2SID, id="g1", name="grep"),
    # No `called`: the result still announces it, once.
    ev("session.tool.failed", sessionID=V2SID, id="g1",
       content=[{"type": "text", "text": "ripgrep: bad pattern"}]),
    ev("session.tool.input.started", sessionID=V2SID, id="x1", name="execute"),
    ev("session.tool.progress", sessionID=V2SID, id="x1", metadata={"toolCalls": [
        {"tool": "alfred.checkout_project", "input": {"project": "smart-home-bot"}}]}),
    ev("session.execution.succeeded", sessionID=V2SID)])
_steps = [(e["step"]["name"], e["step"].get("detail", "")) for e in _t["events"]
          if "step" in e and e["step"]["type"] == "tool"]
_res = {e["step"]["id"]: e["step"] for e in _t["events"]
        if "step" in e and e["step"]["type"] == "result"}
check("a read names the file, by its last parts",
      ("read", "smart-home-bot/deploy/deploy.py") in _steps, _steps)
check("a command (OpenCode 2's `shell`) is its first line, without the cd in front",
      ("shell", "pytest -q tests/") in _steps, _steps)
check("an edit names the file and never shows the change",
      ("edit", "app.py") in _steps and "SECRET" not in repr(_steps), _steps)
check("the task list says how far along and what is next",
      ("todowrite", "1/3 Add the test") in _steps, _steps)
check("a call whose input never came is still announced, without a detail",
      ("grep", "") in _steps, _steps)
check("a household tool inside `execute` names its project",
      ("checkout_project", "smart-home-bot") in _steps, _steps)
check("each call once", len(_steps) == len(set(_steps)) == 6, _steps)
print("\nand what the harness answered, beside each step")
check("a read says how long the file was", _res.get("r1", {}).get("summary") == "240 lines", _res.get("r1"))
_b = _res.get("b1", {})
check("a test run says how it went, with the exit code",
      _b.get("summary") == "exit 1 · 1 failed, 11 passed in 3.10s", _b.get("summary"))
check("  and opens to the end of its output, capped",
      _b.get("output", "").startswith("…\n") and "11 passed" in _b.get("output", "")
      and len(_b.get("output", "")) <= A.OC2_RESULT_MAX + 2, len(_b.get("output", "")))
check("a failed call is marked failed, with why",
      _res.get("g1", {}).get("ok") is False and "bad pattern" in _res["g1"]["summary"], _res.get("g1"))
check("the task list has no response line", "d1" not in _res, _res.keys())
print("\nthe model's working notes, between the steps")
_notes = [e["step"] for e in _t["events"] if "step" in e and e["step"]["type"] == "note"]
check("its reasoning arrives as one note per paragraph, batched",
      "".join(n["text"] for n in _notes) == "Now I see how the deployer works."
      and {n["id"] for n in _notes} == {"m5:0"}, _notes)
_order = [e["step"].get("type") + ":" + str(e["step"].get("id")) for e in _t["events"] if "step" in e]
check("  before the step that followed it",
      _order.index("note:m5:0") < _order.index("tool:b1"), _order)
check("  and never in the answer", "deployer works" not in _t["text"], _t["text"])
_g, _ = run_v2([ev("session.tool.input.started", sessionID=V2SID, id="s1", name="grep"),
                ev("session.tool.called", sessionID=V2SID, id="s1", input={"pattern": "x"}),
                ev("session.tool.success", sessionID=V2SID, id="s1", metadata={"matches": 40},
                   content=[{"type": "text", "text": "Found 40 matches\na\nb"}]),
                ev("session.execution.succeeded", sessionID=V2SID)])
_gr = [e["step"] for e in _g["events"] if "step" in e and e["step"]["type"] == "result"]
check("a search's count is OpenCode's own", _gr and _gr[0]["summary"] == "40 matches", _gr)
check("each response names the call it answers",
      set(_res) <= {"r1", "b1", "e1", "g1"}, _res.keys())

_, (err, retry) = run_v2([ev("session.execution.started", sessionID=V2SID),
                          ev("session.step.failed", sessionID=V2SID,
                             error={"message": "context too long"}),
                          ev("session.execution.failed", sessionID=V2SID, error={})])
check("a failed run is an error, in the step's words",
      err and "context too long" in err, err)
_, (err, retry) = run_v2([ev("session.text.delta", sessionID=V2SID,
                             assistantMessageID="m", ordinal=0, delta="half")])
check("a stream that stops before the run ends is retryable, not an answer",
      err and "part way" in err and retry, (err, retry))
_, (err, retry) = run_v2([ev("permission.asked", sessionID=V2SID,
                             permission="external_directory",
                             patterns=["/etc/*"])])
check("a permission prompt ends the turn saying what was asked",
      err and "external_directory" in err and "/etc/*" in err, err)

print("\nGo running out is read from v2's retry notice")
A._go_out.update(until=0, reset="")
_saved_fb = A.OPENCODE_FALLBACK
A.OPENCODE_FALLBACK = ""
_, (err, retry) = run_v2([ev("session.retry.scheduled", sessionID=V2SID, attempt=1,
                             error={"message": "weekly usage limit reached. It will "
                                               "reset in 2 days 3 hours."})])
check("Go's limit stops the turn and says when it is back",
      err and A._go_is_out() and "2 days 3 hours" in (A._go_out["reset"] or ""),
      (err, A._go_out))
A._go_out.update(until=0, reset="")
A.OPENCODE_FALLBACK = _saved_fb

print("\nthe local engine names its model on its own session")
A.OPENCODE_FALLBACK = "home/gemma4:12b-it-qat"
check("v2 spells the local model as {providerID, id}",
      A._opencode_local_model() == {"providerID": "home", "id": "gemma4:12b-it-qat"},
      A._opencode_local_model())
A._go_out.update(until=time.time() + 3600, reset="1 hour")
made_bodies = []
A.requests = Recorder(
    get=lambda u, kw: (FakeResp(lines=sse([ev("session.execution.succeeded",
                                              sessionID=V2SID)]))
                       if u.endswith("/api/event")
                       else FakeResp(ok=False, status=404)),
    post=lambda u, kw: (made_bodies.append(kw.get("json"))
                        if u.endswith("/api/session") else None,
                        FakeResp(payload={"data": {"id": V2SID}}))[1])
t = A._turn_new(LOGIN, "homeweb:999000111:2026-09-03:dev", "2026-09-03", None,
                "programmer")
err, _ = A._turn_attempt_opencode(t, "hola")
check("with Go out, the local session is made with the local model",
      err is None and made_bodies and made_bodies[0].get("model")
      == {"providerID": "home", "id": "gemma4:12b-it-qat"}, (err, made_bodies))
A._go_out.update(until=0, reset="")
A.OPENCODE_FALLBACK = _saved_fb

print("\nthe watch counts `execute` failing, which v2 reports as a success")
w = A._LocalWatch()
for i in range(A.LOCAL_ERROR_LIMIT):
    w.tool({"id": f"x{i}", "tool": "execute",
            "state": {"status": "running", "input": {"code": f"{{\"code\": {i}}}"}}})
    w.tool({"id": f"x{i}", "tool": "execute",
            "state": {"status": "error", "input": {"code": f"{{\"code\": {i}}}"},
                      "output": "Unexpected token (2:8)"}})
check("four failures in a row, each spelled differently, is a failed turn",
      "fail in a row" in w.why and w.reason[0] == "programmer.local_why_errors", w.why)
w = A._LocalWatch()
for i, st in enumerate(["error", "error", "completed", "error", "error"]):
    w.tool({"id": f"y{i}", "tool": "execute",
            "state": {"status": "running", "input": {"code": str(i)}}})
    w.tool({"id": f"y{i}", "tool": "execute",
            "state": {"status": st, "input": {"code": str(i)}, "output": ""}})
check("  but a success in between starts the count again", not w.why, w.why)

print("\nrecovery reads v2's history, which is newest first")
_hist = {"data": [
    {"type": "idle", "outcome": "succeeded", "time": {"created": 30}},
    {"type": "assistant", "time": {"created": 20, "completed": 25000},
     "content": [{"type": "reasoning", "text": "hmm"},
                 {"type": "text", "text": "Done: the fix is in."}]},
    {"type": "user", "text": "fix it", "time": {"created": 10}},
]}
_msgs = A._oc2_as_v1_messages(_hist)
check("it becomes v1's shape, oldest first",
      [m["info"]["role"] for m in _msgs] == ["user", "assistant"], _msgs)
check("and the finished answer is found",
      A._opencode_unfiled(_msgs, 0) == ("Done: the fix is in.", 25000),
      A._opencode_unfiled(_msgs, 0))

print("\nreadiness reads the agent list on either surface")
for field, surface in (("name", "v1"), ("id", "v2")):
    A.OPENCODE_API = surface
    A._OPENCODE_READY.clear()
    # v1 answers with a bare list, v2 wraps it in {location, data}. Both
    # shapes are here because the unwrap is as easy to get wrong as the field.
    rows = [{field: A.OPENCODE_AGENT}, {field: "build"}]
    A.requests = Recorder(get=lambda u, kw, r=rows, s=surface: FakeResp(
        ok=True, payload=({"data": [] if u.endswith("/api/mcp") else r}
                          if s == "v2" else r)))
    check("  %s names the agent by `%s`" % (surface, field),
          A._opencode_ready(BASE),
          "a field name guessed wrong reads exactly like the agent missing")
A.OPENCODE_API = "v2"
_saved_wait = A.OPENCODE_READY_WAIT_S
A.OPENCODE_READY_WAIT_S = 0
A._OPENCODE_READY.clear()
A.requests = Recorder(get=lambda u, kw: FakeResp(
    ok=True, payload={"data": [{"id": "build"}, {"id": "plan"}]}))
check("  and an opencode without it is not ready", not A._opencode_ready(BASE))
A.OPENCODE_READY_WAIT_S = _saved_wait

# v2 evicts a directory nobody has used for a while and rebuilds it on the next
# request, answering that request with nothing, then part of the list. Read
# once, that was "no agent" -- and a Go retry went to the assistant.
_loading = iter([[], [{"id": "build"}], [{"id": "build"}, {"id": A.OPENCODE_AGENT}]])
A._OPENCODE_READY.clear()
rec_load = Recorder(get=lambda u, kw: FakeResp(ok=True, payload={"data": (
    [] if u.endswith("/api/mcp") else next(_loading))}))
A.requests = rec_load
check("  a directory still loading is waited for, not taken for a missing agent",
      A._opencode_ready(BASE, "/ws/user1"), f"{len(rec_load.gets)} calls")
check("  and it is asked about the member's own directory",
      all((kw.get("params") or {}).get("location[directory]") == "/ws/user1"
          for _, kw in rec_load.gets)
      and [u for u, _ in rec_load.gets].count(BASE + "/api/agent") == 3,
      rec_load.gets)

# Then its MCP servers come up `pending`, and `connected` a moment later. A turn
# that started in between was given no household tools and made an answer up.
_mcp = iter([[{"name": "alfred", "status": {"status": "pending"}}],
             [{"name": "alfred", "status": {"status": "connected"}}]])
A._OPENCODE_READY.clear()
rec_mcp = Recorder(get=lambda u, kw: FakeResp(ok=True, payload={"data": (
    next(_mcp) if u.endswith("/api/mcp") else [{"id": A.OPENCODE_AGENT}])}))
A.requests = rec_mcp
check("  and its household tools are waited for until they connect",
      A._opencode_ready(BASE, "/ws/user1")
      and [u for u, _ in rec_mcp.gets].count(BASE + "/api/mcp") == 2,
      rec_mcp.gets)
A._OPENCODE_READY.clear()
A.requests = Recorder(get=lambda u, kw: FakeResp(ok=True, payload={"data": (
    [{"name": "alfred", "status": {"status": "failed", "error": "refused"}}]
    if u.endswith("/api/mcp") else [{"id": A.OPENCODE_AGENT}])}))
check("  but tools that failed do not keep the Programmer from coding",
      A._opencode_ready(BASE, "/ws/user1"))
A._OPENCODE_READY.clear()
A.requests = Recorder(get=lambda u, kw: FakeResp(ok=False, status=401))
check("  nor one that refuses the password", not A._opencode_ready(BASE))
A.OPENCODE_API = "v1"
A._OPENCODE_READY.clear()
_page = FakeResp(ok=True)
_page.headers = {"content-type": "text/html; charset=utf-8"}
A.requests = Recorder(get=lambda u, kw: _page)
check("  nor OpenCode 2 asked as v1, which answers with its web page",
      not A._opencode_ready(BASE))

A.OPENCODE_API, A.OPENCODE_PASSWORD = _saved_api, _saved_pw
A._OPENCODE_READY.clear()


print("\nthe model's thinking is not the answer")

# What reached a household's chat, verbatim: "El usuario quiere que agregue
# dark mode al proyecto. Necesito continuar explorando el proyecto." That is a
# `reasoning` part, and a reasoning part has a `text` field like any other --
# so filtering on `field == "text"` alone streams the model thinking out loud
# as though it were the reply. No wording in the agent prompt can fix that; it
# is not the model's output being wrong, it is this end reading the wrong parts.
#
# The sequence below is the one measured against a live opencode server: a
# part is announced with its type, and its deltas follow carrying only a
# partID. So the type has to be remembered from the announcement.
_events = [
    ("message.part.updated", {"part": {"id": "p1", "type": "reasoning"}}),
    ("message.part.delta",   {"partID": "p1", "field": "text",
                              "delta": "El usuario quiere que agregue dark mode"}),
    ("message.part.updated", {"part": {"id": "p2", "type": "tool"}}),
    ("message.part.delta",   {"partID": "p2", "field": "text", "delta": "glob(**/*.css)"}),
    ("message.part.updated", {"part": {"id": "p3", "type": "text"}}),
    ("message.part.delta",   {"partID": "p3", "field": "text", "delta": "Listo: "}),
    ("message.part.delta",   {"partID": "p3", "field": "text", "delta": "agregué modo oscuro."}),
    # Never announced: dropped, because dropping a reply is loud and leaking
    # thinking is quiet.
    ("message.part.delta",   {"partID": "p9", "field": "text", "delta": "(unannounced)"}),
    # A different field of a text part is not the text.
    ("message.part.delta",   {"partID": "p3", "field": "reasoning", "delta": "(other field)"}),
]


def _stream(events):
    """The filter exactly as _turn_attempt_opencode applies it."""
    part_types, out = {}, []
    for kind, props in events:
        if kind == "message.part.updated":
            part = props.get("part") or {}
            if part.get("id"):
                part_types[part["id"]] = part.get("type") or ""
            continue
        if kind == "message.part.delta":
            if props.get("field") != "text":
                continue
            if part_types.get(props.get("partID")) != "text":
                continue
            out.append(props.get("delta") or "")
    return "".join(out)


def _activity(events):
    """The tool lines the person sees while it works, as the loop emits them."""
    seen, shown = set(), []
    for kind, props in events:
        if kind != "message.part.updated":
            continue
        part = props.get("part") or {}
        if part.get("type") == "tool" and part.get("id") not in seen:
            seen.add(part.get("id"))
            n = part.get("tool") or part.get("name") or ""
            n = n[len("alfred_"):] if n.startswith("alfred_") else n
            if n:
                shown.append(n)
    return shown


# Hiding the thinking is only half of it. This model answers with `reasoning`
# and `tool` parts and no text until the end, so with the thinking gone there
# was nothing at all: four tool calls of silence, which reads as a hang. The
# tools are what it is *doing*, and they go to the chat's existing step
# channel -- the same one nanobot's tools use.
_work = [
    ("message.part.updated", {"part": {"id": "t1", "type": "tool",
                                       "tool": "alfred_list_projects"}}),
    # The same part again as it runs and finishes: one line, not three.
    ("message.part.updated", {"part": {"id": "t1", "type": "tool",
                                       "tool": "alfred_list_projects"}}),
    ("message.part.updated", {"part": {"id": "t2", "type": "tool",
                                       "tool": "read"}}),
]
check("what it is doing reaches the chat",
      _activity(_work) == ["list_projects", "read"], _activity(_work))
check("  and a tool is announced once, not once per state change",
      _activity(_work).count("list_projects") == 1)
check("  with the bridge's prefix stripped",
      "alfred_" not in "".join(_activity(_work)))
check("  and app.py emits them as steps",
      "'step': {'type': 'tool'" in pathlib.Path(__file__).with_name("app.py")
      .read_text(encoding="utf-8"))

_got = _stream(_events)
check("only the answer is streamed", _got == "Listo: agregué modo oscuro.", _got)
check("  the thinking never reaches the chat",
      "El usuario quiere" not in _got, _got)
check("  nor does tool output", "glob(" not in _got, _got)

# And the guard the whole thing rests on: the source really does check the
# part type, not just the field. A future edit that drops it puts the thinking
# straight back into the household's chat.
_src = pathlib.Path(__file__).with_name("app.py").read_text(encoding="utf-8")
check("  and app.py filters on the part type, not only the field",
      "part_types.get(props.get('partID')) != 'text'" in _src)

# --- OpenCode Go out: its refusal is read ------------------------------------

print("\nOpenCode Go's usage limit")
# Go's own words, as opencode relayed them on 2026-09-30 (the workspace id in
# the real message is left out).
REFUSAL = ("weekly usage limit reached. It will reset in 4 days 9 hours. To continue "
           "using this model now, enable usage from your available balance")
check("the reset is read from Go's words",
      A._go_reset(REFUSAL) == (4 * 86400 + 9 * 3600, "4 days 9 hours"), A._go_reset(REFUSAL))
check("and an hour when it names none", A._go_reset("usage limit reached")[0] == 3600)
check("a retry on the limit is a refusal; any other retry, or status, is not",
      A._go_refused({"status": {"type": "retry", "message": REFUSAL}}) == REFUSAL
      and A._go_refused({"status": {"type": "retry", "message": "Endpoint is unavailable"}}) is None
      and A._go_refused({"status": {"type": "busy"}}) is None)

limited = [
    {"type": "session.status", "properties": {"sessionID": SID, "status": {"type": "busy"}}},
    {"type": "session.status", "properties": {"sessionID": SID, "status": {
        "type": "retry", "attempt": 1, "message": REFUSAL}}},
    {"type": "message.part.delta", "properties": {
        "sessionID": SID, "partID": "p", "field": "text", "delta": "NEVER READ"}},
]
posted = []
A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": SID})
                       if "/session/" in u and "/event" not in u
                       else FakeResp(lines=sse(limited))),
    post=lambda u, kw: posted.append((u, kw)) or FakeResp(payload={"id": SID}))

_saved_fb = A.OPENCODE_FALLBACK
A.OPENCODE_FALLBACK = ""
A._go_out.update(until=0.0, reset="")
turn = a_turn()
err, retry = A._turn_attempt_opencode(turn, "hello")
check("with no fallback the turn ends at once, saying when Go is back, instead of "
      "sitting 'working' until the reset", err and "4 days 9 hours" in err and retry is False,
      (err, retry))
check("and opencode's retry loop is stopped", any("/abort" in u for u, _ in posted),
      [u for u, _ in posted])

A.OPENCODE_FALLBACK = "home/ornith:9b"
A._go_out.update(until=0.0, reset="")
posted.clear()
turn = a_turn()
err, retry = A._turn_attempt_opencode(turn, "hello")
check("with a fallback the refused attempt is retried", err and retry is True, (err, retry))
prompt = [kw.get("json") for u, kw in posted if u.endswith("/prompt_async")]
check("its first attempt went to Go, as the agent's own model", prompt and "model" not in prompt[0],
      prompt)
posted.clear()
A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": SID})
                       if "/session/" in u and "/event" not in u
                       else FakeResp(lines=sse([{"type": "session.idle",
                                                 "properties": {"sessionID": SID}}]))),
    post=lambda u, kw: posted.append((u, kw)) or FakeResp(payload={"id": SID}))
emitted = []
_saved_emit = A._turn_emit
A._turn_emit = lambda t, ev: emitted.append(ev)
err, retry = A._turn_attempt_opencode(turn, "hello")
A._turn_emit = _saved_emit
prompt = [kw.get("json") for u, kw in posted if u.endswith("/prompt_async")]
check("the retry names the local model on the message",
      prompt and prompt[0].get("model") == {"providerID": "home", "modelID": "ornith:9b"}, prompt)
check("and says so in the chat, with when Go is back",
      any("4 days 9 hours" in str(ev.get("hint", "")) for ev in emitted), emitted)
posted.clear()
err, retry = A._turn_attempt_opencode(a_turn(), "next question")
prompt = [kw.get("json") for u, kw in posted if u.endswith("/prompt_async")]
check("every turn after it goes straight to the local model until the reset",
      prompt and prompt[0].get("model", {}).get("modelID") == "ornith:9b", prompt)
A._go_out.update(until=0.0, reset="")
posted.clear()
err, retry = A._turn_attempt_opencode(a_turn(), "after the reset")
prompt = [kw.get("json") for u, kw in posted if u.endswith("/prompt_async")]
check("and after the reset, back to Go", prompt and "model" not in prompt[0], prompt)
A.OPENCODE_FALLBACK = _saved_fb

print("\nGo out of allowance as a failure, at the handover (2026-11-28)")
# What Go answers a turn the local model handed it: a 429 `provider.go-limit`,
# as session.execution.failed. It used to end the turn on the `---` alone.
GO_LIMIT_FAIL = [
    ev("session.execution.started", sessionID=V2SID),
    ev("session.execution.failed", sessionID=V2SID,
       error={"type": "provider.go-limit", "status": 429, "message": REFUSAL}),
]
A._go_out.update(until=0.0, reset="")
_saved_api2 = (A.OPENCODE_API, A.OPENCODE_PASSWORD)
A.OPENCODE_API, A.OPENCODE_PASSWORD = "v2", "pw"
A.requests = Recorder(
    get=lambda u, kw: (FakeResp(lines=sse(GO_LIMIT_FAIL)) if u.endswith("/api/event")
                       else FakeResp(ok=True, payload={"data": {"id": V2SID}})),
    post=lambda u, kw: FakeResp(payload={"data": {"id": V2SID}}))
t = A._turn_new(LOGIN, "homeweb:999000111:2026-09-02:dev", "2026-09-02", None, "programmer")
t.update(go=True, escalated="wrote a tool call as text", escalated_said="it wrote a call out",
         local_tried=True)
err, retry = A._turn_attempt_opencode(t, "go")
check("the turn ends saying the local model stopped and when Go is back",
      err and "4 days 9 hours" in err and "it wrote a call out" in err and retry is False,
      (err, retry))
check("and Go is marked out until then", A._go_is_out(), A._go_out)
A._go_out.update(until=0.0, reset="")
A.OPENCODE_API, A.OPENCODE_PASSWORD = _saved_api2

# --- one issue, one conversation, whatever the clock says ---------------------

print("\nsilence does not split a Programmer conversation")
H = 3600 * 1000
T0 = 1790762203631
day_msgs = [
    {"role": "user", "text": "Fix request #10", "ts": T0, "conv": T0},
    {"role": "bot", "text": "design", "ts": T0 + H // 2, "conv": T0},
    {"role": "user", "text": "Seguimos con el pedido #10", "ts": T0 + 5 * H, "conv": T0},
    {"role": "bot", "text": "working", "ts": T0 + 5 * H + 60000, "conv": T0},
]
prog = A._split_sessions(day_msgs, "programmer")
check("in the Programmer, four hours of quiet in one conversation leave it one conversation",
      len(prog) == 1 and prog[0]["start"] == T0, prog)
check("which the old folder name reaches too", len(A._split_sessions(day_msgs, "programador")) == 1)
check("elsewhere silence still splits, as it always has",
      len(A._split_sessions(day_msgs, None)) == 2 and len(A._split_sessions(day_msgs, "teacher")) == 2)
other = day_msgs[:2] + [{"role": "user", "text": "otra cosa", "ts": T0 + 5 * H, "conv": T0 + 5 * H}]
check("and in the Programmer a different id is still a different conversation",
      len(A._split_sessions(other, "programmer")) == 2)

import subprocess as _sp
_page = open(os.path.join(SRC, "templates", "chat.html"), encoding="utf-8").read()
_a = _page.index("  function splitConversations(msgs) {")
_b = _page.index("    return out;\n  }", _a) + len("    return out;\n  }")
_js = ("const SESSION_GAP = 3 * 60 * 60 * 1000;\n" + _page[_a:_b] +
       "\nconst msgs = " + json.dumps(day_msgs) + ";\n"
       "let SPACE = 'programmer'; const p = splitConversations(msgs).length;\n"
       "SPACE = ''; const o = splitConversations(msgs).length;\n"
       "console.log(JSON.stringify([p, o]));")
if shutil.which("node"):
    _out = _sp.run(["node", "-e", _js.replace("const SPACE", "let SPACE")], capture_output=True, text=True)
    check("the page agrees: one conversation in the Programmer, two in the ordinary chat",
          _out.stdout.strip() == "[1,2]", (_out.stdout, _out.stderr[-300:]))
else:
    # The image the deployer tests in has no node; the checkout's run has it.
    print("  SKIP  node is not installed here: the page's half is checked where it is")

print("\nan issue continued on another day keeps its opencode session")
_conn = A._opencode_conn()
_conn.execute("DELETE FROM sessions")
_conn.execute("INSERT INTO sessions (chat_id, session_id, directory, api, created) VALUES (?,?,?,?,?)",
              (f"homeweb:{LOGIN}:2026-09-30:dev:{T0}", "ses_ISSUE10", "", "v1", 100))
_conn.commit()
A._opencode_carry(_conn, f"homeweb:{LOGIN}:2026-10-01:dev:{T0}")
_rows = dict(_conn.execute("SELECT chat_id, session_id FROM sessions").fetchall())
check("the next day's key finds the conversation's session",
      _rows.get(f"homeweb:{LOGIN}:2026-10-01:dev:{T0}") == "ses_ISSUE10", _rows)
check("and it moves rather than copies, so a missed reply is filed under one day only",
      f"homeweb:{LOGIN}:2026-09-30:dev:{T0}" not in _rows, _rows)
A._opencode_carry(_conn, f"homeweb:{LOGIN}:2026-10-01:dev:{T0 + 1}")
check("another conversation is not given it",
      f"homeweb:{LOGIN}:2026-10-01:dev:{T0 + 1}" not in dict(
          _conn.execute("SELECT chat_id, session_id FROM sessions").fetchall()))
_conn.execute("INSERT INTO sessions (chat_id, session_id, directory, api, created) VALUES (?,?,?,?,?)",
              (f"homeweb:{LOGIN}:2026-09-30:edu:{T0}", "ses_TEACHER", "", "v1", 100))
_conn.commit()
A._opencode_carry(_conn, f"homeweb:{LOGIN}:2026-10-01:edu:{T0}")
check("and only the Programmer's conversations carry over",
      f"homeweb:{LOGIN}:2026-10-01:edu:{T0}" not in dict(
          _conn.execute("SELECT chat_id, session_id FROM sessions").fetchall()))
_conn.close()

# --- a handover between engines ----------------------------------------------

print("\nGo out, then back: each engine is told what the other did")
CONV = 1790900000001
DAYH = "2026-10-02"
CHAT = f"homeweb:{LOGIN}:{DAYH}:dev:{CONV}"
A.OPENCODE_FALLBACK = "home/ornith:9b"
for i, (role, text) in enumerate([("user", "Fix request #77, asked of Alfred: lights are slow"),
                                  ("bot", "Found it: the skill polls every light. Proposal: cache the state."),
                                  ("user", "Sí, hacelo"),
                                  ("bot", "EARLY WORK"),
                                  ("user", "sigue")]):
    A.append_user_history(LOGIN, {"role": role, "text": text, "ts": CONV + i * 60000, "conv": CONV},
                          DAYH, "programmer")
_conn = A._opencode_conn(); _conn.execute("DELETE FROM sessions"); _conn.execute("DELETE FROM seen")
_conn.execute("INSERT INTO sessions (chat_id, session_id, directory, api, created) VALUES (?,?,?,?,?)",
              (CHAT, "ses_GO", "/state/nanobot-code-workspace/user1", "v1", 100))
_conn.commit(); _conn.close()
made_sessions = []
def _post(u, kw):
    posted.append((u, kw))
    if u.endswith("/session"):
        made_sessions.append(u); return FakeResp(payload={"id": "ses_LOCAL"})
    return FakeResp(payload={"id": "ses_LOCAL"})
idle_stream = sse([{"type": "session.idle", "properties": {"sessionID": "ses_LOCAL"}},
                   {"type": "session.idle", "properties": {"sessionID": "ses_GO"}}])
A.requests = Recorder(get=lambda u, kw: (FakeResp(ok=True, payload={"id": "x"})
                                         if "/session/" in u and "/event" not in u
                                         else FakeResp(lines=idle_stream)), post=_post)
A._go_out.update(until=A.time.time() + 3600, reset="4 days")
posted.clear()
def _turn_on(chat):
    return A._turn_new(LOGIN, chat, DAYH, None, "programmer")
t1 = _turn_on(CHAT)
A._turn_attempt_opencode(t1, "sigue")
prompts = [(u, kw.get("json")) for u, kw in posted if u.endswith("/prompt_async")]
check("the local model gets a session of its own, not Go's",
      made_sessions and prompts and "/session/ses_LOCAL/" in prompts[0][0]
      and t1.get("oc_key") == "local:" + CHAT, (made_sessions, prompts[:1]))
first = prompts[0][1]["parts"][0]["text"] if prompts else ""
check("and starts from a handover: the request, what was said, text only",
      first.startswith("[Handover]") and "lights are slow" in first and "EARLY WORK" in first
      and first.rstrip().endswith("sigue"), first[:400])
check("not the turn's own message twice", first.count("sigue") == 1, first[-200:])
posted.clear()
A.append_user_history(LOGIN, {"role": "bot", "text": "LOCAL DID THIS", "ts": CONV + 10 * 60000,
                              "conv": CONV}, DAYH, "programmer")
A.append_user_history(LOGIN, {"role": "user", "text": "y ahora?", "ts": CONV + 11 * 60000,
                              "conv": CONV}, DAYH, "programmer")
A._opencode_seen(f"{LOGIN}:{CONV}:local", set_ms=CONV + 10 * 60000 + 1)
A._turn_attempt_opencode(_turn_on(CHAT), "y ahora?")
second = [kw.get("json") for u, kw in posted if u.endswith("/prompt_async")][0]["parts"][0]["text"]
check("its next turn in the same session is not handed the same things again",
      not second.startswith("[Handover]"), second[:200])
A._go_out.update(until=0.0, reset="")
posted.clear()
A._turn_attempt_opencode(_turn_on(CHAT), "y ahora?")
back = [(u, kw.get("json")) for u, kw in posted if u.endswith("/prompt_async")]
text_back = back[0][1]["parts"][0]["text"] if back else ""
check("Go, back, returns to its own session",
      back and "/session/ses_GO/" in back[0][0] and "model" not in back[0][1], back[:1])
check("and is told what the local model did while it was away",
      text_back.startswith("[Handover] You take this conversation over") and "LOCAL DID THIS" in text_back, text_back[:300])
A.OPENCODE_FALLBACK = _saved_fb

# --- the local model first, Go when it gets stuck ------------------------------

print("\nthe local model first, and Go only when the person asks (2026-11-29)")
A.OPENCODE_FALLBACK = "home/ornith-1.5:9b"
_saved_first, _saved_render = A.OPENCODE_LOCAL_FIRST, A._studio_rendering
A._studio_rendering = lambda: False
A._go_out.update(until=0.0, reset="")
CONVL = 1790900000777


def _lt():
    return A._turn_new(LOGIN, f"homeweb:{LOGIN}:{DAYH}:dev:{CONVL}", DAYH, CONVL, "programmer")


A.OPENCODE_LOCAL_FIRST = False
check("by default Go goes first", A._opencode_engine(_lt(), "hola") == "go")
A.OPENCODE_LOCAL_FIRST = True
check("with `first`, the local model does", A._opencode_engine(_lt(), "hola") == "local")
check("  even in a turn it already failed: Go is not spent on its own",
      A._opencode_engine({**_lt(), "go": True}, "hola") == "local")
A._studio_rendering = lambda: True
check("  and while the Studio is rendering: the card is waited for, not Go",
      A._opencode_engine(_lt(), "hola") == "local")
A._studio_rendering = lambda: False
A._go_out.update(until=A.time.time() + 3600, reset="2 days")
check("  and with Go out, local whatever the order",
      A._opencode_engine({**_lt(), "go": True}, "hola") == "local")
A._go_out.update(until=0.0, reset="")
_label = A.t_for(LOGIN, "programmer.retry_go")
check("the button's message goes to Go", A._opencode_engine(_lt(), "ctx\n\n" + _label) == "go")
check("  for that message only: the next is local again", A._opencode_engine(_lt(), "otra cosa") == "local")
_c = A._opencode_conn(); _c.execute("DELETE FROM seen"); _c.commit(); _c.close()
check("  a conversation with no pin starts on the local model", A._opencode_engine(_lt(), "otra") == "local")
for _said in ("retry on Go", "hacelo con Go", "probá en go por favor", "use OpenCode Go",
              "ctx\n\nintentalo usando Go"):
    check(f"  asked in words, {_said!r}, goes to Go", A._opencode_asked_for_go(LOGIN, _said), _said)
for _said in ("let's go", "go ahead and deploy", "ready to go", "give it a go", "golang build",
              "the Go module", "Mentioned Go earlier\n\nnow fix the bug"):
    check(f"  but not {_said!r}", not A._opencode_asked_for_go(LOGIN, _said), _said)
_c = A._opencode_conn(); _c.execute("DELETE FROM seen"); _c.commit(); _c.close()


def _tool(pid, tool, status="completed", **inp):
    return {"id": pid, "type": "tool", "tool": tool, "state": {"status": status, "input": inp}}


w = A._LocalWatch()
for i in range(3):
    w.tool(_tool(f"r{i}", "read", filePath="/w/app.py", offset=i * 100))
check("three reads of one file, in pieces, are work", not w.why, w.why)
w.tool(_tool("r3", "read", filePath="/w/app.py"))
check("  a fourth is going round in circles", "read /w/app.py 4 times" in w.why, w.why)
w = A._LocalWatch()
for i in range(3):
    w.tool(_tool(f"g{i}", "grep", pattern="def main"))
check("the same call three times is stuck", "same grep call 3 times" in w.why, w.why)
w = A._LocalWatch()
w.tool(_tool("p", "read", status="pending"))
w.tool(_tool("p", "read", status="running", filePath="/w/a"))
w.tool(_tool("p", "read", status="completed", filePath="/w/a"))
check("a part is counted once, however many updates it gets", w.steps == 1, w.steps)
w = A._LocalWatch()
for i in range(60):
    w.tool(_tool(f"s{i}", "read", filePath=f"/w/f{i}"))
check("sixty first reads and no edit is an investigation, not stuck (2026-11-30)", not w.why, w.why)
for i in range(60, A.LOCAL_LOOK_CEILING):
    w.tool(_tool(f"s{i}", "read", filePath=f"/w/f{i}"))
check("but a hundred and twenty is wandering", "120 reads and searches" in w.why, w.why)
w = A._LocalWatch()
for rnd in range(3):
    for i in range(8):
        w.tool(_tool(f"r{rnd}-{i}", "read", filePath=f"/w/f{i}"))
check("going back over the same files is stuck well before that",
      "went back over" in w.why and w.looks <= 24, (w.why, w.looks))
w = A._LocalWatch()
for i in range(A.LOCAL_LOOK_CEILING + 20):
    w.tool(_tool(f"b{i}", "bash", command=f"cmake --build build --target t{i}"))
check("but forty shell commands is a build, not a model going nowhere (2026-11-28)", not w.why, w.why)
w = A._LocalWatch()
w.tool(_tool("e", "edit", filePath="/w/a", oldString="x", newString="y"))
_red = _tool("t", "bash", command="python -m pytest -q")
_red["state"]["output"] = "2 failed, 3 passed in 0.1s"
w.tool(_red)
check("an edit and red tests at the end is a failed turn", "tests failing" in w.at_end(), w.why)
w = A._LocalWatch()
w.tool(_red)
check("  red tests without an edit are not (a bug being reproduced)", not w.at_end())
w = A._LocalWatch()
w.tool(_tool("e", "edit", filePath="/w/a", oldString="x", newString="y"))
w.tool(_red)
_green = _tool("t2", "bash", command="python -m pytest -q")
_green["state"]["output"] = "5 passed in 0.1s"
w.tool(_green)
check("  nor red then green", not w.at_end())

# 2026-11-27: the local model's whole answer, twice running.
LEAKED = ("I'll start by opening the project and reading its own instructions before touching anything.\n\n"
          "<tool_call>\n<function=tools.alfred.list_projects>\n</function>\n</tool_call>")
w = A._LocalWatch()
check("a tool call written as text is a failed turn", "tool call as text" in w.at_end(LEAKED), w.why)
check("  and says so to the person", w.reason[0] == "programmer.local_why_leaked", w.reason)
w = A._LocalWatch()
check("  a bare <function=...> line is one too",
      w.at_end("Reading it.\n<function=read>\n<parameter=path>a.py</parameter>\n</function>"), w.why)
w = A._LocalWatch()
check("  talking about the format inside a code fence is not",
      not w.at_end("Qwen spells a call like this:\n\n```xml\n<tool_call>\n<function=read>\n"
                   "</function>\n</tool_call>\n```\n\nthe server parses it."), w.why)
w = A._LocalWatch()
check("  nor mentioning it inline", not w.at_end("It printed `<tool_call>` instead of calling."), w.why)
stripped = A._strip_leaked_calls(LEAKED)
check("the handover does not pass the markup on",
      "<tool_call>" not in stripped and "list_projects" not in stripped
      and "it never ran" in stripped and stripped.startswith("I'll start by opening"), stripped)
fenced = "See:\n```\n<tool_call>\n<function=x>\n</function>\n</tool_call>\n```\n"
check("  but leaves a fenced example alone", A._strip_leaked_calls(fenced) == fenced,
      A._strip_leaked_calls(fenced))
check("  and plain text unchanged", A._strip_leaked_calls("todo bien") == "todo bien")

LSID = "ses_LOCALFIRST"
looping = [{"type": "message.part.updated", "properties": {
    "sessionID": LSID, "part": {**_tool(f"x{i}", "read", filePath="/w/app.py"), "sessionID": LSID}}}
    for i in range(6)]
posted.clear()
A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": LSID}) if "/session/" in u and "/event" not in u
                       else FakeResp(lines=sse(looping))),
    post=lambda u, kw: posted.append((u, kw)) or FakeResp(payload={"id": LSID}))
emitted = []
A._turn_emit = lambda t, ev: emitted.append(ev)
t = _lt()
err, retry = A._turn_attempt_opencode(t, "arreglá el bug")
prompt = [kw.get("json") for u, kw in posted if u.endswith("/prompt_async")]
check("a local-first turn names the local model", prompt and prompt[0].get("model", {}).get("modelID")
      == "ornith-1.5:9b", prompt)
check("  stuck, it is stopped, and not handed to Go", err is None and retry is False
      and not t.get("go") and any("/abort" in u for u, _ in posted), (err, retry, [u for u, _ in posted]))
check("  the chat says why, in the person's language",
      A.t_for(LOGIN, "programmer.local_stopped", why=A.t_for(LOGIN, "programmer.local_why_repeat", n=4))
      in t["text"], t["text"][-300:])
check("  and the Go button is offered, which is the asking",
      t.get("last_step_failed") is True and _label in A._retry_on_go_offer(t), t["text"][-200:])
posted.clear()
A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": LSID}) if "/session/" in u and "/event" not in u
                       else FakeResp(lines=sse([{"type": "session.idle", "properties": {"sessionID": LSID}}]))),
    post=lambda u, kw: posted.append((u, kw)) or FakeResp(payload={"id": LSID}))
check("the conversation does not move to Go", A._opencode_engine(_lt(), "más") == "local")

_c = A._opencode_conn(); _c.execute("DELETE FROM seen"); _c.commit(); _c.close()
A._go_out.update(until=A.time.time() + 3600, reset="2 days")
A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": LSID}) if "/session/" in u and "/event" not in u
                       else FakeResp(lines=sse(looping))),
    post=lambda u, kw: posted.append((u, kw)) or FakeResp(payload={"id": LSID}))
_t_out = _lt()
_lt_text = lambda: _t_out["text"]
err, retry = A._turn_attempt_opencode(_t_out, "arreglá el bug")
check("stuck with Go out, the turn stops and says when Go is back", retry is False and err is None
      and "2 days" in _lt_text(), _lt_text())
A._go_out.update(until=0.0, reset="")

A.requests = Recorder(
    get=lambda u, kw: (FakeResp(ok=True, payload={"id": LSID}) if "/session/" in u and "/event" not in u
                       else FakeResp(lines=sse([{"type": "session.idle", "properties": {"sessionID": LSID}}]))),
    post=lambda u, kw: posted.append((u, kw)) or FakeResp(payload={"id": LSID}))
t = _lt()
emitted.clear()
_saved_holds = A._studio_holds_card
A._studio_holds_card = lambda: True
err, _ = A._turn_attempt_opencode(t, "explicame")
A._studio_holds_card = _saved_holds
check("a local turn that finishes is not a failure", err is None and not t.get("go"), err)
check("  and one that has to wait for the Studio's card says so, rather than nothing",
      any(ev.get("hint") == A.t_for(LOGIN, "programmer.waiting_card") for ev in emitted), emitted)
check("  and, its last step having worked, offers no Go button",
      t.get("last_step_failed") is False and A._retry_on_go_offer(t) == "" and _label not in t["text"],
      t["text"])
t["last_step_failed"] = True
_offer = A._retry_on_go_offer(t)
check("  one whose last step failed ends with a button to try it on Go",
      ":::ask" in _offer and _label in _offer and _label in t["text"], _offer)
A._turn_emit = _saved_emit

# The worker: a hand-over is tried again at once, even after the local model
# said something -- which an ordinary failure with text on screen never is.
_calls = []
def _fake_attempt(turn, *a):
    _calls.append(turn.get("go"))
    if len(_calls) == 1:
        turn["text"] = "partial"
        turn.update(go=True, escalate=True)
        return "stuck", True
    return None, False
_saved_attempt, _saved_finish = A._turn_attempt, A._turn_finish
A._turn_attempt, A._turn_finish = _fake_attempt, lambda t, e=None: _calls.append(("finish", e))
A._turn_worker(_lt(), None, None, "x", False, "programmer")
A._turn_attempt, A._turn_finish = _saved_attempt, _saved_finish
check("the worker hands a stuck turn to Go at once, text or not",
      _calls[:2] == [None, True] and _calls[-1] == ("finish", None), _calls)
A.OPENCODE_LOCAL_FIRST, A._studio_rendering = _saved_first, _saved_render
A.OPENCODE_FALLBACK = _saved_fb

print("\nrecovery finds a long conversation by the day it was last written")
# A Programmer conversation begun nine days ago and still going today: its
# session was *created* back then. The sweep used to skip it, so a portal
# restart mid-turn lost the answer for good (2026-12-06).
_saved_req, _saved_api, _saved_q = A.requests, A.OPENCODE_API, A._queue_running
A.OPENCODE_API = "v2"
A._queue_running = lambda *a: False
_scope = A.CHAT_SPACES[A.OPENCODE_SPACE]["scope"]
_today = A.datetime.now(A.TASKS_TZ).strftime("%Y-%m-%d")
_old = (A.datetime.now(A.TASKS_TZ) - A.timedelta(days=9)).strftime("%Y-%m-%d")
_conn = A._opencode_conn()
_saved_rows = _conn.execute("SELECT chat_id, session_id, directory, api, created FROM sessions").fetchall()
_conn.execute("DELETE FROM sessions")
_conn.execute("INSERT INTO sessions (chat_id, session_id, directory, api, created) VALUES (?,?,?,?,?)",
              (f"homeweb:{LOGIN}:{_today}:{_scope}:777", "ses_long", "", "v2", int(A.time.time()) - 9 * 86400))
_conn.execute("INSERT INTO sessions (chat_id, session_id, directory, api, created) VALUES (?,?,?,?,?)",
              (f"homeweb:{LOGIN}:{_old}:{_scope}:555", "ses_stale", "", "v2", int(A.time.time()) - 9 * 86400))
_conn.commit()
_conn.close()
_answer = {"data": [{"type": "assistant", "time": {"created": 20, "completed": int(A.time.time() * 1000)},
                     "content": [{"type": "text", "text": "Pinout added to the README."}]},
                    {"type": "user", "text": "draw the pinout", "time": {"created": 10}}]}
A.requests = Recorder(get=lambda u, kw: FakeResp(ok=True, payload=_answer))
check("the missed answer of a conversation started nine days ago is filed", A._opencode_recover_once() == 1)
_filed = [m for m in A.load_user_history(LOGIN, _today, A.OPENCODE_SPACE) if m.get("recovered")]
check("  in today's conversation", [(m["text"], m.get("conv")) for m in _filed]
      == [("Pinout added to the README.", 777)], _filed)
check("  and a conversation last written nine days ago is left alone",
      not any("ses_stale" in u for u, _kw in A.requests.gets), A.requests.gets)
A.requests, A.OPENCODE_API, A._queue_running = _saved_req, _saved_api, _saved_q
_conn = A._opencode_conn()
_conn.execute("DELETE FROM sessions")
_conn.executemany("INSERT INTO sessions (chat_id, session_id, directory, api, created) VALUES (?,?,?,?,?)", _saved_rows)
_conn.commit()
_conn.close()

print()
if failures:
    print(f"{len(failures)} FAILED: {', '.join(failures)}")
    raise SystemExit(1)
print("all checks passed")
