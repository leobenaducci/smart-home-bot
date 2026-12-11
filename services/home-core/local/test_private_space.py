"""The private chat keeps no record, and its turns only run on a local model.

Run: python local/test_private_space.py   (needs Flask; skips loudly without it)

docs/private-space.md, fix request #10. Pinned here, on the portal's side:

- a private turn leaves nothing on disk: no history file, no `.conv`, no
  location, no title, no problem report, no background task -- checked by
  walking the whole scratch tree for a marker taken from the message;
- every door that files or copies a conversation refuses it (the page's
  history POST, PUT, feedback, report, branch, queue, delegation into it);
- the durable relay drops what is addressed to a private chat;
- it is not offered to other chats;
- what the assistant is sent: the `private` profile, `no_escalate`, and the
  transcript the tab sent, inside the turn's own text.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-private-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32,
                  DEBUG_API_KEY="d" * 32)

USER = "999000111"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}]' % USER)

sys.path.insert(0, dst)
import app as A  # noqa: E402

for init in ("init_problem_reports_db", "init_improve_db"):
    if hasattr(A, init):
        getattr(A, init)()
A.app.config["TESTING"] = True
client = A.app.test_client()
with client.session_transaction() as s:
    s["user"] = USER
    s["csrf_token"] = "tok"
H = {"X-CSRF-Token": "tok"}
DAY = time.strftime("%Y-%m-%d")

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


# Built at run time so the copied source tree cannot contain it.
MARK = "zq" + uuid.uuid4().hex


def traces(root=tmp):
    """Every file under the scratch tree whose bytes contain MARK."""
    hits = []
    needle = MARK.encode()
    for d, _, files in os.walk(root):
        for fn in files:
            p = os.path.join(d, fn)
            try:
                with open(p, "rb") as f:
                    if needle in f.read():
                        hits.append(os.path.relpath(p, root))
            except OSError:
                pass
    return hits


print("the space")
check("private is a space", A._valid_space("private") == "private")
check("it is marked as keeping no record", A.PRIVATE_SPACES == ("private",))
check("not offered to other chats", "`private`" not in A._build_professions_hint_block())
try:
    A._history_dir(USER, "private")
    check("_history_dir raises for private", False, "no exception")
except A._NoRecord:
    check("_history_dir raises for private", True)
check("load returns nothing", A.load_user_history(USER, DAY, "private") == [])
check("append files nothing",
      A.append_user_history(USER, {"role": "user", "text": MARK, "ts": 1}, DAY, "private") is False)
check("no day stems", A._history_day_stems(USER, space="private") == [])
conv, fresh = A._conv_resolve(USER, DAY, None, "private")
check("a conversation id without a sidecar", conv > 0 and fresh)

print("doors that file or copy a conversation")
body = {"role": "user", "text": MARK, "ts": 1, "conv": 1, "date": DAY, "space": "private"}
for method, url, payload in [
        ("post", "/chat/history", body),
        ("put", "/chat/history", {"messages": [body], "date": DAY, "space": "private"}),
        ("post", "/chat/feedback", {"ts": 1, "rating": "up", "date": DAY, "space": "private"}),
        ("post", "/chat/report", {"date": DAY, "space": "private", "note": MARK}),
        ("post", "/chat/fork", {"ts": 1, "date": DAY, "space": "private"})]:
    r = getattr(client, method)(url, json=payload, headers=H)
    check(f"{method.upper()} {url} refused", r.status_code == 403, r.status_code)
r = client.post("/chat/queue", json={"content": MARK, "space": "private", "date": DAY, "conv": 5},
                headers=H)
check("queueing refused", r.status_code == 400, r.status_code)
check("no problem report row",
      not os.path.exists(A.PROBLEM_REPORTS_DB_PATH)
      or sqlite3.connect(A.PROBLEM_REPORTS_DB_PATH).execute(
          "select count(*) from problem_reports").fetchone()[0] == 0)

print("the durable relay")
for ev in ({"type": "message", "text": MARK},
           {"type": "task", "event": "start", "task_id": "t1", "label": MARK}):
    r = client.post("/chat/agent-event",
                    json={**ev, "chat_id": f"homeweb:{USER}:{DAY}:private:123"},
                    headers={"X-Proxy-Secret": "p" * 32, "X-Proxy-User": USER})
    data = r.get_json(silent=True) or {}
    check(f"agent-event {ev['type']} dropped, answered 200",
          r.status_code == 200 and data.get("recorded") is False,
          (r.status_code, data))

print("a private turn")
sent = {}


class FakeResp:
    ok = True
    status_code = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_lines(self):
        yield b'data: ' + json.dumps({"choices": [{"delta": {"content": "reply " + MARK}}]}).encode()
        yield b"data: [DONE]"

    def close(self):
        pass


def fake_post(url, json=None, **kw):
    if url.endswith("/chat/completions"):
        sent.update(json or {})
        return FakeResp()
    raise AssertionError(f"unexpected POST {url}")


A.requests.post = fake_post
A._nanobot_for = lambda u: ("http://nanobot.test/v1", 2)
earlier = [{"role": "user", "text": "earlier question " + MARK},
           {"role": "bot", "text": "earlier answer"}]
r = client.post("/chat/send", headers=H, json={
    "content": "now " + MARK, "space": "private", "date": DAY, "conv": 0,
    "transcript": earlier, "location": {"lat": 1.0, "lng": 2.0, "acc": 5},
    "documents": ["whatever"]})
stream = r.get_data(as_text=True)
for _ in range(50):
    if sent:
        break
    time.sleep(0.1)
check("the turn streamed", r.status_code == 200 and "reply" in stream, (r.status_code, stream[:200]))
check("profile is private", sent.get("profile") == "private", sent.get("profile"))
check("no_escalate is sent", sent.get("no_escalate") is True)
content = json.dumps(sent.get("messages"))
check("the transcript rides in the turn", "earlier question" in content and "earlier answer" in content)
check("chat_id names the private scope", ":private" in (sent.get("chat_id") or ""), sent.get("chat_id"))
time.sleep(0.5)
hits = traces()
check("nothing on disk carries the conversation", not hits, hits)
hist = os.path.join(A.HISTORY_DIR, USER)
check("no private folder was made",
      not os.path.isdir(os.path.join(hist, "private")))

print("usage")
check("a private turn's usage is counted as private", A._usage_scope("private") == "private")
check("an ordinary turn is unchanged",
      A._usage_scope(f"websocket:homeweb:{USER}:{DAY}:1787544867402") == "")

print("the page")
page = client.get("/chat/private")
html = page.get_data(as_text=True)
check("/chat/private renders", page.status_code == 200, page.status_code)
check("it says nothing is saved", "private-banner" in html)
check("no report button", 'id="report-btn"' not in html)
check("images only, no documents", 'accept="image/*"' in html)
check("the page knows it is private", "const PRIVATE = SPACE === 'private';" in html)
import re as _re
import subprocess as _sp
if shutil.which("node"):
    bad = []
    for i, js in enumerate(_re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, _re.S)):
        path = os.path.join(tmp, f"private-{i}.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(js)
        if _sp.run(["node", "--check", path], capture_output=True).returncode:
            bad.append(i)
    check("its inline scripts parse", not bad, bad)
normal = client.get("/chat/legal").get_data(as_text=True)
check("another space keeps its report button", 'id="report-btn"' in normal)

print("the transcript")
seed = A._private_seed([{"role": "user", "text": "a"}, {"role": "bot", "text": "b"},
                        {"role": "system", "text": "ignored"}, "junk"])
check("roles kept, junk ignored", seed and "You: a" in seed and "Alfred: b" in seed
      and "ignored" not in seed)
big = [{"role": "user", "text": "x" * 2000}] * 40
check("held to its size", len(A._private_seed(big)) < A.PRIVATE_SEED_CHARS + 400)
check("nothing to carry is None", A._private_seed([]) is None and A._private_seed("no") is None)

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{len(failures)} failed: {failures}")
    raise SystemExit(1)
print("\nall checks passed")
