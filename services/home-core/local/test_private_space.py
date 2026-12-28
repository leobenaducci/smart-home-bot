"""The private chat is kept, and nothing of it leaves the house.

Run: python local/test_private_space.py   (needs Flask; skips loudly without it)

docs/private-space.md, fix request #10. Until 2026-12-15 it was incognito; the
household changed it to "kept, local only". Pinned here, on the portal's side:

- it is filed like any chat: history, its own `.conv`, the queue;
- the doors that carry a conversation to something that may be hosted refuse
  it: feedback and problem reports (the Programmer reads them), branching,
  delegation into it, titles;
- a push about a private answer says there is one, never what it says;
- what the assistant is sent: the `private` profile and `no_escalate`, and no
  transcript (the assistant keeps the conversation now).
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
check("it is marked local only", A.PRIVATE_SPACES == ("private",))
check("not offered to other chats", "`private`" not in A._build_professions_hint_block())
check("append files it",
      A.append_user_history(USER, {"role": "user", "text": "kept " + MARK,
                                 "ts": int(time.time() * 1000)}, DAY, "private"))
check("load reads it back",
      any(MARK in m.get("text", "") for m in A.load_user_history(USER, DAY, "private")))
check("its day is listed", DAY in A._history_day_stems(USER, space="private"))
check("filed under its own folder",
      os.path.isdir(os.path.join(A.HISTORY_DIR, USER, "private")))
# The titler may be a hosted model (CHAT_TITLE_URL), so a private chat is
# never handed to it.
check("not offered for titling",
      MARK not in json.dumps(A._title_pending(USER, int(time.time() * 1000)), default=str))

print("doors that would carry it out of the house")
body = {"role": "user", "text": MARK, "ts": 1, "conv": 1, "date": DAY, "space": "private"}
r = client.post("/chat/history", json=body, headers=H)
check("POST /chat/history files it", r.status_code == 200, r.status_code)
for method, url, payload in [
        ("post", "/chat/feedback", {"ts": 1, "rating": "up", "date": DAY, "space": "private"}),
        ("post", "/chat/report", {"date": DAY, "space": "private", "note": MARK}),
        ("post", "/chat/fork", {"ts": 1, "date": DAY, "space": "private"})]:
    r = getattr(client, method)(url, json=payload, headers=H)
    check(f"{method.upper()} {url} refused", r.status_code == 403, r.status_code)
check("no problem report row",
      not os.path.exists(A.PROBLEM_REPORTS_DB_PATH)
      or sqlite3.connect(A.PROBLEM_REPORTS_DB_PATH).execute(
          "select count(*) from problem_reports").fetchone()[0] == 0)

print("a push says there is an answer, never what it says")
pushed = []
A.send_ntfy = lambda topic, message, **kw: pushed.append(message) or True
A._ntfy_topic = lambda u: "topic"
A._user_watching = lambda u: False
A._turn_deliver({"user": USER, "text": "secret " + MARK, "day": DAY, "space": "private",
                 "conv": 7, "id": "t"})
check("the reply was filed",
      any(MARK in m.get("text", "") and m.get("role") == "bot"
          for m in A.load_user_history(USER, DAY, "private")))
check("the push carries no text", pushed and all(MARK not in m for m in pushed), pushed)
pushed.clear()
A._turn_deliver({"user": USER, "text": "ordinary " + MARK, "day": DAY, "space": None,
                 "conv": 7, "id": "t2"})
check("an ordinary push still quotes it", pushed and MARK in pushed[0], pushed)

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
check("no transcript rides in the turn", "earlier question" not in content)
check("chat_id names the private scope", ":private" in (sent.get("chat_id") or ""), sent.get("chat_id"))
geo = [h for h in traces() if "geo" in h]
check("no location was stored from it", not geo, geo)

print("a file attached in Private")
import io  # noqa: E402
import logging  # noqa: E402
SECRET = "saldo-" + MARK


class Lines(logging.Handler):
    seen = []

    def emit(self, record):
        self.seen.append(record.getMessage())


A.app.logger.addHandler(Lines())
A.app.logger.setLevel(logging.INFO)


def upload(space, name="extracto-secreto.txt"):
    return client.post("/chat/upload-doc", headers=H, data={
        "file": (io.BytesIO(SECRET.encode()), name), "space": space}).get_json()["id"]


def say(space, docs, words="read it"):
    sent.clear()
    client.post("/chat/send", headers=H, json={"content": words, "space": space, "date": DAY, "conv": 0,
                                               "documents": docs}).get_data()
    for _ in range(50):
        if sent and not A._queue_running(USER, sent.get("chat_id") or ""):
            break
        time.sleep(0.1)
    time.sleep(0.3)
    return json.dumps(sent.get("messages"))


doc = upload("private")
kept = A._doc_path(USER, doc)
check("it is read, and kept until it is sent", os.path.exists(kept))
check("the log does not say what it is called", not any("extracto-secreto" in x for x in Lines.seen), Lines.seen)
check("no other chat can have it", SECRET not in say("", [doc]) and os.path.exists(kept))
got = say("private", [doc])
check("the private model reads it", SECRET in got and sent.get("profile") == "private", got[:200])
check("  and once answered, only the conversation keeps it", not os.path.exists(kept))
doc = upload("private")
check("with no words at all", SECRET in say("private", [doc], ""))
doc = upload("")
check("one attached elsewhere is as it was", SECRET in say("", [doc]) and os.path.exists(A._doc_path(USER, doc)))
doc = upload("private")
item = A._queue_item(USER, DAY, 1, "private", "x", [], [doc])

A._taken_keep("homeweb:gone", "running", [item])
A._taken_done(item["id"], failed=True)
check("not answered: it waits to be tried again", os.path.exists(A._doc_path(USER, doc)))
A._taken_forget(USER, ["homeweb:gone"])
check("  and goes with the conversation", not os.path.exists(A._doc_path(USER, doc)))


print("usage")
check("a private turn's usage is counted as private", A._usage_scope("private") == "private")
check("an ordinary turn is unchanged",
      A._usage_scope(f"websocket:homeweb:{USER}:{DAY}:1787544867402") == "")

print("the page")
page = client.get("/chat/private")
html = page.get_data(as_text=True)
check("/chat/private renders", page.status_code == 200, page.status_code)
check("it shows its banner", "private-banner" in html)
check("no report button", 'id="report-btn"' not in html)
check("pictures and documents", 'id="file-input" accept="image/*,.pdf,.docx,.xlsx' in html)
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

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{len(failures)} failed: {failures}")
    raise SystemExit(1)
print("\nall checks passed")
