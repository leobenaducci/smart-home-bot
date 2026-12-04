"""`ntfy-send` from an assistant: the push is also a conversation in the chat.

Run: python local/test_agent_notify.py   (needs Flask; skips without it)

A scheduled job that alerts with `ntfy-send` published straight to ntfy: no
link, and its words were nowhere else, so the tap opened today's chat and
showed nothing (backup-watch, 2026-12-03). The script now asks
/chat/agent-notify first: filed as a conversation of its own in today's chat,
titled, pushed with a link that opens it. Only the caller's own topic; any
other one is refused, and the script then publishes as it always did.
"""
import os
import shutil
import sys
import tempfile
from urllib.parse import parse_qs, urlparse

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-agentnotify-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
PROXY_SECRET = "p" * 32
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET=PROXY_SECRET, DEBUG_API_KEY="d" * 32)
USER1 = "999000111"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}]' % USER1)
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


pushes = []
A._ntfy_topic = lambda u: "Tomi" if u == USER1 else None
A.send_ntfy = lambda topic, message, **kw: pushes.append((topic, message, kw)) or True
watching = {"on": False}
A._user_watching = lambda u: watching["on"]

client = A.app.test_client()
H = {"X-Proxy-Secret": PROXY_SECRET, "X-Proxy-User": USER1}


def notify(body, headers=H):
    return client.post("/chat/agent-notify", headers=headers, json=body)


print("the person's own topic")
r = notify({"topic": "Tomi", "title": "Backups", "message": "share (vault): did not run"})
j = r.get_json()
check("filed and pushed", r.status_code == 200 and j.get("filed") and j.get("pushed"), j)
day, conv = j.get("date"), j.get("conv")
check("in today's chat, the household's today", day == A._tasks_today().isoformat(), day)
hist = A.load_user_history(USER1, day)
mine = [e for e in hist if e.get("conv") == conv]
check("as a conversation of its own, titled", len(mine) == 1
      and mine[0]["text"] == "**Backups**\n\nshare (vault): did not run" and mine[0]["role"] == "bot", mine)
topic, message, kw = pushes[-1]
check("the push keeps its title and its words", topic == "Tomi" and kw.get("title") == "Backups"
      and message == "share (vault): did not run", pushes[-1])
q = parse_qs(urlparse(kw.get("click") or "").query)
check("and its tap opens that conversation", urlparse(kw.get("click") or "").path == "/chat"
      and q.get("date") == [day] and q.get("conv") == [str(conv)], kw.get("click"))
check("a topic matched regardless of case", notify(
    {"topic": "tomi", "message": "x"}).get_json().get("filed") is True)
untitled = [e for e in A.load_user_history(USER1, day) if e.get("text") == "x"]
check("no title line when the title is the default", len(untitled) == 1)

print("\nwhat is refused")
n = len(pushes)
r = notify({"topic": "Mora", "title": "Hi", "message": "for somebody else"})
check("somebody else's topic: not filed, so the script publishes it itself",
      r.status_code == 409 and r.get_json().get("filed") is False and len(pushes) == n, r.get_json())
check("an empty message", notify({"topic": "Tomi", "message": "  "}).status_code == 400)
check("without the assistant's credentials", client.post(
    "/chat/agent-notify", json={"topic": "Tomi", "message": "x"}).status_code == 403)

print("\nwhile the person is in the chat")
watching["on"] = True
n = len(pushes)
r = notify({"topic": "Tomi", "title": "Backups", "message": "seen live"})
check("filed, not pushed", r.get_json().get("filed") and r.get_json().get("pushed") is False
      and len(pushes) == n, r.get_json())
watching["on"] = False

print("\nthe script")
SCRIPT = os.path.join(SRC, "..", "..", "nanobot", "config", "ntfy-send")
if not os.path.isfile(SCRIPT):   # inside the portal's image, which holds only the portal
    print("  skip  ntfy-send is not beside this checkout")
else:
    script = open(SCRIPT, encoding="utf-8").read()
    check("ntfy-send asks the portal first, as its own person",
          "/chat/agent-notify" in script and "X-Proxy-User: $HOMECORE_USER_ID" in script)
    check("and publishes straight to ntfy when the portal does not file it",
          script.index("/chat/agent-notify") < script.index('"$NTFY_URL/$TOPIC"'))
    check("and what it publishes itself opens the chat showing the message when tapped",
          '/chat?welcome=' in script and '-H "Click: $CLICK"' in script and '"click": os.environ["CLICK"]' in script)

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
