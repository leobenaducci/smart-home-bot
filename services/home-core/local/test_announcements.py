"""Family announcements, and the widget's one list of what is coming.

Run: python local/test_announcements.py   (needs Flask; skips loudly without it)

A parent tells the whole family something -- through Alfred, whose
family-message skill posts to /chat/announce as them. It goes into the family
group of the family chat, so everyone's phone rings, and it is on everyone's
widget (/chat/api/upcoming `items`) until it is over. One with a time is a
family reminder too: the family group hears it again when it is due, once.
A child cannot post one.
"""
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homeweb-announce-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
_repo_i18n = os.path.join(SRC, "..", "..", "..", "i18n")
if not os.path.isdir(os.path.join(dst, "i18n")) and os.path.isdir(_repo_i18n):
    shutil.copytree(_repo_i18n, os.path.join(dst, "i18n"))
os.chdir(dst)
PROXY = "p" * 32
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET=PROXY, DEBUG_API_KEY="d" * 32,
                  HOMECORE_MEMBERS="user1,user2,user3", HOMECORE_ADMIN_MEMBERS="user1,user2",
                  FAMILY_FILE=os.path.join(dst, "family.json"))

TOMI, MORA, JUANA = "999000111", "999000222", "999000333"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    json.dump([{"username": TOMI, "member": "user1", "nanobot_id": 1},
               {"username": MORA, "member": "user2", "nanobot_id": 2},
               {"username": JUANA, "member": "user3", "nanobot_id": 3}], f)
with open(os.path.join(dst, "family.json"), "w", encoding="utf-8") as f:
    json.dump({"people": [
        {"person": "tomi", "member": "user1", "display_name": "Tomi", "parents": True, "active": True},
        {"person": "mora", "member": "user2", "display_name": "Mora", "parents": True, "active": True},
        {"person": "juana", "member": "user3", "display_name": "Juana", "parents": False, "active": True}],
        "groups": [{"id": "family", "name": "Family", "preset": True,
                    "members": ["user1", "user2", "user3"]},
                   {"id": "parents", "name": "Parents", "preset": True,
                    "members": ["user1", "user2"]}]}, f)

sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_family_chat_db()
A.init_tasks_db()
A.app.config["TESTING"] = True
pushes = []
A._geo_push_control = lambda user, tag, extra=None: pushes.append((user, tag, extra or {}))
A._notify_user = lambda user, message, **kw: pushes.append((user, 'notify', {'text': message}))
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + repr(detail)}")
    if not cond:
        failures.append(label)


def H(login):
    return {'X-Proxy-Secret': PROXY, 'X-Proxy-User': login}


def group_texts():
    conn = A._fc_conn()
    try:
        return [r[0] for r in conn.execute("SELECT text FROM fc_messages WHERE thread='g:family' ORDER BY id")]
    finally:
        conn.close()


c = A.app.test_client()
now = datetime.now(A.TASKS_TZ)
later = (now + timedelta(hours=3)).replace(second=0, microsecond=0)

print("a parent announces; a child cannot")
r = c.post('/chat/announce', json={'text': 'Comemos donde la abuela', 'when': later.strftime('%Y-%m-%d %H:%M')},
           headers=H(TOMI))
j = r.get_json()
check("a parent's is posted", r.status_code == 200 and j['ok'] and j['at_ms'] == int(later.timestamp() * 1000), j)
check("into the family group, saying when", group_texts() and group_texts()[-1].startswith('📢 Comemos donde la abuela (')
      and later.strftime('%H:%M') in group_texts()[-1], group_texts())
check("and everyone else's phone rings", sorted(u for u, *_ in pushes) == sorted([MORA, JUANA]), pushes)
r = c.post('/chat/announce', json={'text': 'No hay colegio'}, headers=H(JUANA))
check("a child's is refused, saying why", r.status_code == 403 and 'parent' in r.get_json()['error'], r.get_json())
check("empty is refused", c.post('/chat/announce', json={'text': ' '}, headers=H(TOMI)).status_code == 400)
check("an unreadable date is refused, saying the format",
      'YYYY-MM-DD' in c.post('/chat/announce', json={'text': 'x', 'when': 'el sábado'},
                             headers=H(TOMI)).get_json()['error'])
past = (now - timedelta(days=2)).strftime('%Y-%m-%d')
check("one already over is refused",
      c.post('/chat/announce', json={'text': 'x', 'when': past}, headers=H(TOMI)).status_code == 400)
r = c.post('/chat/announce', json={'text': 'La secadora está en reparación'}, headers=H(MORA))
check("one with no date is posted too", r.status_code == 200 and r.get_json()['at_ms'] is None, r.get_json())
check("and shows for a week",
      abs(r.get_json()['until_ms'] - (time.time() + 7 * 86400) * 1000) < 60_000, r.get_json())
check("signed out is refused", A.app.test_client().post('/chat/announce', json={'text': 'x'}).status_code == 401)

print("\nthe widget: reminders, chores and announcements in one list")
conn = A._tasks_conn()
try:
    today = A._tasks_today().isoformat()
    yesterday = (A._tasks_today() - timedelta(days=1)).isoformat()
    conn.execute("INSERT INTO tasks (title, icon, assignee, due_date, time_start, status, created_by, created_at) VALUES "
                 "('Lavar la loza', '🍽️', ?, ?, '23:59', 'pending', 'x', 0)", (JUANA, today))
    conn.execute("INSERT INTO tasks (title, icon, assignee, due_date, status, created_by, created_at) VALUES "
                 "('Ordenar la pieza', '', ?, ?, 'pending', 'x', 0)", (JUANA, yesterday))
    conn.execute("INSERT INTO tasks (title, icon, assignee, due_date, status, created_by, created_at) VALUES "
                 "('Barrer', '', ?, ?, 'review', 'x', 0)", (JUANA, today))
    conn.execute("INSERT INTO tasks (title, icon, assignee, due_date, status, created_by, created_at) VALUES "
                 "('Lavar la loza', '🍽️', ?, ?, 'pending', 'x', 0)", (JUANA, yesterday))
    conn.execute("INSERT INTO tasks (title, icon, assignee, due_date, status, created_by, created_at) VALUES "
                 "('Regar', '', ?, ?, 'pending', 'x', 0)", (TOMI, today))
    conn.commit()
finally:
    conn.close()


class _Resp:
    ok = True

    def json(self):
        return {'reminders': [{'id': 'a', 'name': 'despertar-juana-605',
                               'next_run_at_ms': int((now + timedelta(days=1)).timestamp() * 1000),
                               'recurring': True}]}


A._nanobot_for = lambda user: ('http://assistant/v1', 3)
A.requests.get = lambda *a, **kw: _Resp()
A._materialize_tasks = lambda day: None
j = c.get('/chat/api/upcoming', headers=H(JUANA)).get_json()
items = j['items']
kinds = [(i['kind'], i['text']) for i in items]
check("announcements, her chores and her reminders are all there",
      {k for k, _ in kinds} == {'announce', 'task', 'reminder'}, kinds)
check("an announcement with no date first, with who said it",
      items[0]['kind'] == 'announce' and items[0]['by'] == 'Mora' and 'secadora' in items[0]['text'], items[0])
timed = [i['at_ms'] for i in items if i.get('at_ms')]
check("then by time, the family plan among them",
      timed == sorted(timed) and ('announce', 'Comemos donde la abuela') in kinds, items)
check("yesterday's unfinished chore is there, marked overdue",
      any(i['text'] == '✅ Ordenar la pieza' and i['overdue'] for i in items), items)
check("yesterday's copy of a chore due again today is not listed twice",
      [t for _, t in kinds].count('🍽️ Lavar la loza') == 1, kinds)
check("one waiting for approval is done as far as she is concerned", all('Barrer' not in t for _, t in kinds), kinds)
check("somebody else's chore is not hers", all('Regar' not in t for _, t in kinds), kinds)
check("her reminder last (tomorrow), named as words", kinds[-1] == ('reminder', 'Despertar juana'), kinds)

print("\na family reminder rings once, when it is due")
conn = A._fc_conn()
try:
    conn.execute("UPDATE fc_announcements SET at_ms=? WHERE text='Comemos donde la abuela'",
                 (int(time.time() * 1000) - 60_000,))
    conn.commit()
finally:
    conn.close()
before = len(group_texts())
A._announce_tick()
check("said again in the family group", group_texts()[before:] == ['🔔 Comemos donde la abuela'], group_texts())
A._announce_tick()
check("and only once", len(group_texts()) == before + 1, group_texts())
conn = A._fc_conn()
try:
    conn.execute("INSERT INTO fc_announcements (author, text, at_ms, until_ms, created) VALUES (?,?,?,?,?)",
                 (TOMI, 'Muy tarde', int(time.time() * 1000) - 3 * 3600_000,
                  int(time.time() * 1000) + 3600_000, 0))
    conn.commit()
finally:
    conn.close()
A._announce_tick()
check("one hours late (the portal was down) is not rung now", 'Muy tarde' not in ' '.join(group_texts()),
      group_texts())

print("\nlisting and taking one down")
lst = c.get('/chat/announcements', headers=H(JUANA)).get_json()['announcements']
check("anyone can list them", any(a['text'].startswith('La secadora') for a in lst), lst)
ann = next(a for a in lst if a['text'].startswith('La secadora'))
check("a child cannot take one down",
      c.post('/chat/announce/remove', json={'id': ann['id']}, headers=H(JUANA)).status_code == 403)
check("a parent can", c.post('/chat/announce/remove', json={'id': ann['id']}, headers=H(TOMI)).get_json()['removed'] == 1)
check("and it is gone from the widget",
      all('secadora' not in i['text'] for i in c.get('/chat/api/upcoming', headers=H(JUANA)).get_json()['items']))

shutil.rmtree(tmp, ignore_errors=True)
print("\nall checks passed" if not failures else f"\n{len(failures)} FAILED")
raise SystemExit(1 if failures else 0)
