"""Deleting from a private chat: gone from the screen and from Alfred.

Run: python local/test_private_delete.py   (needs Flask; skips loudly without it)

docs/private-space.md, "Deleting". Pinned here, on the portal's side:

- a message is removed from the day's history, and the assistant is asked to
  remove it from its session -- with the conversation's own chat_id and the
  right role;
- a whole conversation goes the same way, and the conversation beside it stays;
- when the assistant cannot forget it, nothing is deleted here either: a message
  gone from the screen and still quotable by Alfred is the failure this exists
  for;
- only the private chat offers it.
"""
import json
import os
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

tmp = tempfile.mkdtemp(prefix="homecore-delete-")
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


_noon = int(time.mktime(time.strptime(DAY + " 12:00", "%Y-%m-%d %H:%M")) * 1000)
C1, C2 = _noon, _noon + 500_000
SEED = [
    {"role": "user", "text": "la clave es tortuga-azul-42", "ts": C1, "conv": C1},
    {"role": "bot", "text": "anotada.", "ts": C1 + 1000, "conv": C1},
    {"role": "user", "text": "¿qué hay para cenar?", "ts": C1 + 2000, "conv": C1},
    {"role": "user", "text": "otra charla", "ts": C2, "conv": C2},
    {"role": "bot", "text": "sí, dime.", "ts": C2 + 1000, "conv": C2},
]


def seed():
    A.save_user_history(USER, [dict(m) for m in SEED], DAY, "private")


def stored():
    return [m["text"] for m in A.load_user_history(USER, DAY, "private")]


calls = []
answer = {"status": 200}


class Resp:
    def __init__(self, status):
        self.status_code = status
        self.ok = status < 400

    def json(self):
        return {"ok": True}


def fake_post(url, json=None, **kw):
    if url.endswith("/sessions/redact"):
        calls.append(json)
        return Resp(answer["status"])
    raise AssertionError(f"unexpected POST {url}")


A.requests.post = fake_post
A.nanobot_url = lambda nid: "http://nanobot.test/v1"

print("one message")
seed()
r = client.post("/chat/delete", headers=H, json={"date": DAY, "space": "private", "ts": C1})
check("answers ok", r.status_code == 200, r.get_data(as_text=True))
check("gone from the history", "la clave es tortuga-azul-42" not in stored(), stored())
check("the rest is still there", len(stored()) == 4, stored())
check("Alfred was asked to forget it", len(calls) == 1, calls)
c = calls[-1] if calls else {}
check("in that conversation's session",
      c.get("chat_id") == f"homeweb:{USER}:{DAY}:private:{C1}", c)
check("as the user's message", c.get("anchor_role") == "user", c)
check("by its text", c.get("anchor_text") == "la clave es tortuga-azul-42", c)

calls.clear()
r = client.post("/chat/delete", headers=H,
                json={"date": DAY, "space": "private", "ts": C2 + 1000})
check("an answer is matched as Alfred's", (calls or [{}])[-1].get("anchor_role") == "assistant",
      calls)

seed()
calls.clear()
r = client.post("/chat/delete", headers=H, json={
    "date": DAY, "space": "private", "ts": C1 + 2000 + 40_000,   # the page's clock
    "role": "user", "text": "¿qué hay para cenar?"})
check("a bubble the page drew is found by its words", r.status_code == 200
      and "¿qué hay para cenar?" not in stored(), (r.status_code, stored()))
r = client.post("/chat/delete", headers=H, json={
    "date": DAY, "space": "private", "ts": C1 + 40_000, "role": "bot",
    "text": "la clave es tortuga-azul-42"})
check("but not from the other side", r.status_code == 404, r.status_code)

print("a whole conversation")
seed()
calls.clear()
r = client.post("/chat/delete", headers=H, json={"date": DAY, "space": "private", "conv": C1})
check("answers ok", r.status_code == 200, r.get_data(as_text=True))
check("all of it gone", stored() == ["otra charla", "sí, dime."], stored())
check("its session deleted", calls == [{"channel": "websocket", "conversation": True,
                                        "chat_id": f"homeweb:{USER}:{DAY}:private:{C1}"}], calls)

print("when Alfred cannot forget it")
for status in (503, 409):
    seed()
    answer["status"] = status
    r = client.post("/chat/delete", headers=H, json={"date": DAY, "space": "private", "ts": C1})
    check(f"{status}: refused", r.status_code >= 400, r.status_code)
    check(f"{status}: nothing deleted here", len(stored()) == 5, stored())
answer["status"] = 200


def boom(*a, **k):
    raise OSError("down")


A.requests.post = boom
seed()
r = client.post("/chat/delete", headers=H, json={"date": DAY, "space": "private", "ts": C1})
check("unreachable: refused", r.status_code == 503, r.status_code)
check("unreachable: nothing deleted", len(stored()) == 5, stored())
A.requests.post = fake_post

print("only the private chat")
A.save_user_history(USER, [dict(m) for m in SEED], DAY, None)
r = client.post("/chat/delete", headers=H, json={"date": DAY, "ts": C1})
check("the ordinary chat refuses", r.status_code == 403, r.status_code)
check("and keeps the message", len(A.load_user_history(USER, DAY, None)) == 5)
r = client.post("/chat/delete", headers=H, json={"date": DAY, "space": "private"})
check("naming nothing is refused", r.status_code == 400, r.status_code)
r = client.post("/chat/delete", headers=H, json={"date": DAY, "space": "private", "ts": 42})
check("a message that is not there is a 404", r.status_code == 404, r.status_code)

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{len(failures)} failed: {failures}")
    raise SystemExit(1)
print("\nall checks passed")
