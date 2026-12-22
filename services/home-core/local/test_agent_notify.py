"""`ntfy-send` from an assistant: the push is also a conversation in the chat.

Run: python local/test_agent_notify.py   (needs Flask; skips without it)

A scheduled job that alerts with `ntfy-send` published straight to ntfy: no
link, and its words were nowhere else, so the tap opened today's chat and
showed nothing (backup-watch, 2026-12-03). The script now asks
/chat/agent-notify first: filed as a conversation of its own in today's chat,
titled, pushed with a link that opens it. Another member's topic is an alert
for them, kept in their chat under the sender's name (an "Ok" to one was taken
for the answer to something else, 2026-12-21). Any other topic is refused, and
the script then publishes as it always did.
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
USER1, USER2 = "999000111", "999000222"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}, {"username": "%s", "nanobot_id": 3}]' % (USER1, USER2))
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


pushes = []
A._ntfy_topic = lambda u: {USER1: "Tomi", USER2: "Mora"}.get(u)
A._tasks_display_name = lambda u: {USER1: "Tomi", USER2: "Mora"}[u]
ntfy_up = {"on": True}
A.send_ntfy = lambda topic, message, **kw: pushes.append((topic, message, kw)) or ntfy_up["on"]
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
r = notify({"topic": "Familia", "title": "Hi", "message": "for a group"})
check("a topic that is no member's: not filed, so the script publishes it itself",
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

print("\nan alert for another member")
watching["on"] = True
r = notify({"topic": "mora", "title": "🩺 Tomi needs an adult", "message": "Le duele la panza.", "urgent": True})
watching["on"] = False
check("filed and pushed, even with their chat open", r.status_code == 200 and r.get_json().get("pushed") is True,
      r.get_json())
theirs = A.load_user_history(USER2, day)
check("in THEIR chat, with who it is from", len(theirs) == 1 and theirs[0]["text"].endswith("— Tomi")
      and theirs[0].get("alert_from") == "Tomi" and not theirs[0].get("conv"), theirs)
check("and not in the sender's", not any("panza" in e["text"] for e in A.load_user_history(USER1, day)))
topic, message, kw = pushes[-1]
check("at high priority, to them", topic == "Mora" and kw.get("priority") == 4, pushes[-1])
A.append_user_history(USER2, {"role": "user", "text": "Ok", "conv": 5}, day)
ctx = A._event_context_block(USER2, "Ok")
check("their assistant is told what the Ok is about", "Le duele la panza" in ctx
      and "alert from Tomi's assistant" in ctx, ctx)
check("and that it answers Tomi only when told to", "send Tomi nothing" in ctx
      and "unless they specifically tell you to" in ctx, ctx)
r = notify({"topic": "Mora", "message": "ya llegué", "from": "Pili", "alert_from": "Pili"})
last = A.load_user_history(USER2, day)[-1]
check("an ordinary one is not urgent, and the sender cannot be made up",
      pushes[-1][2].get("priority") is None and last["alert_from"] == "Tomi", (pushes[-1], last))
notify({"topic": "Mora", "message": "a" * 600})
check("an alert is pushed whole", len(pushes[-1][1]) == 600, len(pushes[-1][1]))
ntfy_up["on"] = False
r = notify({"topic": "Mora", "message": "otra cosa"})
check("a push that fails is left to the script", r.status_code == 502 and r.get_json().get("filed") is False,
      r.get_json())
ntfy_up["on"] = True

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
    import json as _json
    import subprocess
    fake = tempfile.mkdtemp()
    with open(os.path.join(fake, "curl"), "w") as f:      # keeps what it was given
        f.write('#!/bin/sh\ncase "$*" in *agent-notify*) cat > "$OUT/body"; echo "$REPLY";; '
                '*) echo "$*" > "$OUT/direct"; echo "{}";; esac\n')
    os.chmod(os.path.join(fake, "curl"), 0o755)

    def run(*args, reply='{"filed": true}'):
        for n in ("body", "direct"):
            if os.path.exists(os.path.join(fake, n)):
                os.remove(os.path.join(fake, n))
        p = subprocess.run(["sh", SCRIPT, *args], capture_output=True, text=True, env={
            **os.environ, "PATH": fake + ":" + os.environ["PATH"], "OUT": fake, "REPLY": reply,
            "HOMECORE_URL": "http://x", "HOMECORE_USER_ID": USER1, "HOMECORE_PROXY_TOKEN": "t",
            "NTFY_CREDENTIALS": "a:b", "NTFY_BASE_URL": "http://n"})
        read = lambda n: open(os.path.join(fake, n)).read() if os.path.exists(os.path.join(fake, n)) else ""
        return p, _json.loads(read("body") or "{}"), read("direct")

    p, sent, direct = run("--urgent", "Mora", "help", "T")
    check("--urgent is passed on, and the arguments keep their places", p.returncode == 0
          and sent == {"topic": "Mora", "title": "T", "message": "help", "urgent": True} and not direct, (p, sent))
    p, sent, direct = run("Mora", "hi")
    check("without it, not urgent", sent.get("urgent") is False and sent.get("topic") == "Mora", sent)
    p, sent, direct = run("--urgent", "Mora", "help", reply='{"filed": false}')
    check("refused by the portal: sent straight, still urgent", "Priority: high" in direct, direct)
    p, sent, direct = run("--urgent", "Mora", "Vienen?", "T", "Si|No")
    check("and with buttons", '"priority": 4' in direct and '"label"' in direct, direct)
    shutil.rmtree(fake, ignore_errors=True)
    check("and what it publishes itself opens the chat showing the message when tapped",
          '/chat?welcome=' in script and '-H "Click: $CLICK"' in script and '"click": os.environ["CLICK"]' in script)

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
