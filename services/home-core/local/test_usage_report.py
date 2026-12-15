"""The Sunday usage report: the right week, the right sums, sent once.

Run: python local/test_usage_report.py   (needs Flask; skips loudly without it)

Rows are written straight into a scratch usage.db: two people across this
week and the one before, a free local turn and an unpriced one. The report
must count the seven days ending yesterday, compare with the week before,
leave the local turn out of the money, name the unpriced one, file the
text in each admin's chat and push once -- and only on a Sunday morning.
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import date, datetime, timedelta

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-usage-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
# The deployer stages the catalogue into the build context; so does this.
# In the image it is already beside app.py (and copied above); in a checkout
# it is the repository's.
if not os.path.isdir(os.path.join(dst, "i18n")):
    shutil.copytree(os.path.join(SRC, "..", "..", "..", "i18n"), os.path.join(dst, "i18n"))
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "999000111", "nanobot_id": 1}, {"username": "999000222", "nanobot_id": 2}]')

sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


A.init_usage_db()
if hasattr(A, "init_tasks_db"):
    A.init_tasks_db()
A.ADVANCED_USERS.clear()
A.ADVANCED_USERS.add("999000111")
A._spend_name = lambda login: {"999000111": "Tomi", "999000222": "Mora"}.get(login, login)

SUNDAY = date(2026, 12, 13)
conn = sqlite3.connect(A.USAGE_DB_PATH)


def row(user, day, model, provider, cost, prompt=1000, cached=500, completion=100):
    conn.execute("INSERT INTO token_usage (username, ts, day, model, provider, prompt_tokens, "
                 "cached_tokens, completion_tokens, cost_usd) VALUES (?,?,?,?,?,?,?,?,?)",
                 (user, 1, day.isoformat(), model, provider, prompt, cached, completion, cost))


row("999000111", SUNDAY - timedelta(days=1), "claude-haiku-4.5", "custom", 1.50)
row("999000111", SUNDAY - timedelta(days=7), "claude-haiku-4.5", "custom", 0.50)
row("999000222", SUNDAY - timedelta(days=3), "claude-sonnet-4.5", "anthropic", 2.50)
row("999000222", SUNDAY - timedelta(days=2), "bolt.gguf", "ollama_bolt", 0.0)
row("999000222", SUNDAY - timedelta(days=2), "mystery", "somewhere", None)
row("999000111", SUNDAY, "claude-haiku-4.5", "custom", 9.00)                       # today: next week
row("999000111", SUNDAY - timedelta(days=8), "claude-haiku-4.5", "custom", 3.00)   # week before
conn.commit()

print("the text")
uconn = A._usage_conn()
text, push = A._usage_report_text("999000111", uconn, SUNDAY)
check("the week is the seven days ending yesterday", "06/12" in text and "12/12" in text, text[:80])
check("today and the week before are not in the total", "Total: $4.50" in text and "$9.00" not in text, text)
check("compared with the week before", "$3.00" in text and "+50%" in text, text)
check("by person, most expensive first", text.index("Mora") < text.index("Tomi"), text)
check("the local turn is free and counted", ": 20%" in text and "bolt.gguf" in text, text)
check("the most expensive model first", text.index("claude-sonnet") < text.index("claude-haiku"), text)
check("the unpriced turn is named", text.rstrip().splitlines()[-1].startswith("1 "), text)
check("the push carries the total", "$4.50" in push, push)
check("an empty week sends nothing", A._usage_report_text("999000111", uconn, date(2026, 1, 4)) is None)
uconn.close()

print("sending")
pushed = []
A._notify_user = lambda user, msg, **kw: pushed.append((user, msg)) or True
monday = datetime(2026, 12, 14, 10, 0)
A._usage_send_weekly_report(monday, monday.date())
check("not on a Monday", not pushed)
early = datetime(2026, 12, 13, 7, 0)
A._usage_send_weekly_report(early, early.date())
check("not before the hour", not pushed)
sunday = datetime(2026, 12, 13, 10, 0)
A._usage_send_weekly_report(sunday, sunday.date())
check("pushed to the admin", [u for u, _ in pushed] == ["999000111"], pushed)
filed = A.load_user_history("999000111", "2026-12-13")
check("filed in the admin's chat", any("$4.50" in m.get("text", "") for m in filed), filed)
A._usage_send_weekly_report(sunday, sunday.date())
check("only once", len(pushed) == 1, pushed)
check("Mora is not sent it", all(u != "999000222" for u, _ in pushed))

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{len(failures)} failed: {failures}")
    raise SystemExit(1)
print("\nall checks passed")
