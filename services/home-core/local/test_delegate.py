"""One Alfred asking another: the professions, and the person's everyday Alfred.

Run: python local/test_delegate.py   (needs Flask; skips loudly without it)

The Programmer has a shell and the code broker but none of the household's
skills, and answered "I can't reach normal Alfred from this session" instead of
copying a file off the share (2026-12-06). `to: "alfred"` is that reach: a turn
on the person's own assistant, as their everyday Alfred, with a prompt that asks
for the result rather than for a designed piece.
"""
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

tmp = tempfile.mkdtemp(prefix="homecore-delegate-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)

LOGIN = "999000111"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}]' % LOGIN)

sys.path.insert(0, dst)
import app as A  # noqa: E402

turns = []
A._run_nanobot_turn = lambda user, chat_id, text, timeout, profile=None, images=None: (
    turns.append({"chat_id": chat_id, "text": text, "profile": profile}) or "Here it is: <svg/>")
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)[:400]}")
    if not cond:
        failures.append(label)


def ask(body):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"] = LOGIN
        s["csrf_token"] = "x"
    return c.post("/chat/api/delegate", json=body, headers={"X-CSRF-Token": "x"})


try:
    r = ask({"to": "alfred", "from": "programmer", "brief": "the contents of pinout.svg in familia/"})
    body = r.get_json()
    check("the everyday Alfred can be asked", r.status_code == 200 and body.get("answer") == "Here it is: <svg/>", body)
    t = turns[-1]
    check("  as the everyday Alfred: no profession's model or standing block",
          t["profile"] is None and A.STANDING_OPEN not in t["text"], t)
    check("  asked for the result, not for a designed piece",
          "answer with the result itself" in t["text"] and "`document` skill" not in t["text"]
          and t["text"].endswith("the contents of pinout.svg in familia/"), t["text"])
    check("  in a session of its own", t["chat_id"].endswith(":dlg-alfred"), t["chat_id"])

    r = ask({"to": "designer", "from": "programmer", "brief": "a pinout diagram"})
    t = turns[-1]
    check("the Designer is still commissioned as before",
          r.status_code == 200 and t["profile"] == "designer" and "`document` skill" in t["text"], t)

    r = ask({"to": "plumber", "brief": "x"})
    check("an unknown one is refused and the answer names alfred among the choices",
          r.status_code == 400 and "alfred" in r.get_json()["error"], r.get_json())
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if failures:
    print(f"{len(failures)} FAILED: " + ", ".join(failures))
    raise SystemExit(1)
print("all checks passed")
