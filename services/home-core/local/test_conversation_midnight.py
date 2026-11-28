"""A conversation running past midnight stays in the day it started.

Run: python local/test_conversation_midnight.py   (needs Flask; skips without it)

Everything written now is filed under today (`_writing_day`). A conversation
that was still going at midnight was therefore cut in two: the reply to a
message sent at 00:10 went into the new day's file, so the conversation,
opened from the day it started, showed the question and no answer. The day is
also part of the model's session id, so the assistant carried on in a new,
empty session. `_conversation_day` keeps an ongoing conversation in its own day.
"""
import os
import shutil
import sys
import tempfile
import time
from datetime import date

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-midnight-")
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

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


TODAY, YESTERDAY = "2026-08-02", "2026-08-01"
A._tasks_today = lambda: date.fromisoformat(TODAY)
SPACE = "programmer"
NOW = int(time.time() * 1000)

A.app.config["TESTING"] = True
client = A.app.test_client()
with client.session_transaction() as s:
    s["user"] = USER
    s["csrf_token"] = "tok"


def post(**body):
    body.setdefault("date", TODAY)
    return client.post("/chat/history", json=body, headers={"X-CSRF-Token": "tok"})


def convs(day, conv):
    return [m for m in A.load_user_history(USER, day, SPACE) if m.get("conv") == conv]


# A conversation that started yesterday evening, its last answer 20 minutes ago.
GOING = NOW - 2 * 3600 * 1000
A.append_user_history(USER, {"role": "user", "text": "deploy it", "ts": GOING, "conv": GOING},
                      YESTERDAY, SPACE)
A.append_user_history(USER, {"role": "bot", "text": "deployed", "ts": NOW - 20 * 60 * 1000,
                             "conv": GOING}, YESTERDAY, SPACE)
# And one that ended yesterday afternoon.
DONE = NOW - 9 * 3600 * 1000
A.append_user_history(USER, {"role": "user", "text": "hola", "ts": DONE, "conv": DONE},
                      YESTERDAY, SPACE)

print("a conversation still going at midnight keeps its day")
check("its day is yesterday's", A._conversation_day(USER, TODAY, GOING, SPACE) == YESTERDAY)
r = post(role="user", text="and the notes too", ts=NOW, conv=GOING, space=SPACE)
check("the page's message is accepted", r.status_code == 200, r.status_code)
check("and filed with the rest of the conversation",
      [m["text"] for m in convs(YESTERDAY, GOING)][-1] == "and the notes too"
      and not convs(TODAY, GOING), (convs(YESTERDAY, GOING), convs(TODAY, GOING)))
day, conv, space, chat_id = A._queue_conv(USER, {"date": TODAY, "conv": GOING, "space": SPACE})
check("a queued message addresses the same session",
      day == YESTERDAY and chat_id == A._conv_chat_id(USER, YESTERDAY, GOING, SPACE)
      and f":{YESTERDAY}:" in chat_id, (day, chat_id))
turn = A._turn_new(USER, chat_id, day, GOING, SPACE)
turn["text"] = "notes deployed"
A._turn_deliver(turn)
check("and the reply lands beside its question",
      convs(YESTERDAY, GOING)[-1].get("text") == "notes deployed" and not convs(TODAY, GOING),
      convs(YESTERDAY, GOING)[-1])

print("\nanything else is filed under today, as before")
check("a conversation that ended hours ago, picked up again",
      A._conversation_day(USER, TODAY, DONE, SPACE) == TODAY)
check("no conversation named", A._conversation_day(USER, TODAY, 0, SPACE) == TODAY)
check("a conversation yesterday's file does not have",
      A._conversation_day(USER, TODAY, NOW - 60000, SPACE) == TODAY)
check("the same conversation in another space",
      A._conversation_day(USER, TODAY, GOING, "designer") == TODAY)
check("a day that is not today is left alone",
      A._conversation_day(USER, "2026-07-15", GOING, SPACE) == "2026-07-15")
check("nonsense is left alone", A._conversation_day(USER, "nope", GOING, SPACE) == "nope")
post(role="user", text="new one", ts=NOW, conv=NOW, space=SPACE)
check("a new conversation after midnight starts today",
      [m["text"] for m in convs(TODAY, NOW)] == ["new one"], convs(TODAY, NOW))

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
