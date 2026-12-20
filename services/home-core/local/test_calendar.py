"""The phone's calendars, as Alfred and the widget read them.

Run: python local/test_calendar.py   (needs Flask; skips loudly without it)

The Alfred app reads every calendar on the phone -- each Google account,
Outlook, Samsung's -- and sends what is coming as one snapshot
(/chat/calendar/sync). This pins what the store has to get right:

- a snapshot replaces the last one, so an event deleted on the phone is gone;
- one person's calendar is never another's;
- an all-day event is on its own date: Android stores it at midnight UTC, which
  in a timezone west of Greenwich is the evening before;
- before a phone has sent anything, Alfred is told how to fix that rather than
  "you have nothing on", which would be a lie;
- the widget lists the next ones.
"""
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

TZ = "America/Sao_Paulo"          # UTC-3: all-day events land on the wrong day if read naively
tmp = tempfile.mkdtemp(prefix="homecore-calendar-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32,
                  DEBUG_API_KEY="d" * 32, TASKS_TZ=TZ)

TOMI = "999000111"
MORA = "999000222"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2},'
            ' {"username": "%s", "nanobot_id": 3}]' % (TOMI, MORA))

sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_calendar_db()
A.init_family_chat_db()     # the widget also reads announcements
A.init_tasks_db()           # and chores
A.app.config['TESTING'] = True
# No assistant to ask for reminders in a test: the widget leaves that part out.
A._upcoming_reminders = lambda username, limit: None

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


def client_for(user):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s['user'] = user
    return c


tomi, mora = client_for(TOMI), client_for(MORA)
zone = ZoneInfo(TZ)
today = datetime.now(zone).date()
tomorrow = today + timedelta(days=1)


def at(day, hh, mm=0):
    return int(datetime.combine(day, datetime.min.time(), zone).replace(hour=hh, minute=mm).timestamp() * 1000)


def utc_midnight(day):
    return int(datetime.combine(day, datetime.min.time(), timezone.utc).timestamp() * 1000)


def sync(c, events, calendars=None):
    r = c.post('/chat/calendar/sync', json={
        'events': events, 'from_ms': at(today, 0), 'to_ms': at(today + timedelta(days=35), 0),
        'calendars': calendars or [{'name': 'tomi@example.com', 'account': 'tomi@example.com'},
                                   {'name': 'Calendario', 'account': 'tomi.outlook@example.com'}]})
    return r, (r.get_json() or {})


print("\nbefore the phone has sent anything")
r = tomi.get('/chat/calendar/events')
body = r.get_json() or {}
check("Alfred is told the calendars were never shared, not that the day is empty",
      r.status_code == 404 and body.get('found') is False and 'Calendar' in (body.get('error') or ''), body)

print("\na snapshot from the phone")
soon = int(time.time() * 1000) + 2 * 3_600_000    # two hours ahead, whatever the clock says
r, body = sync(tomi, [
    {'uid': '1:a', 'title': 'Dentista Tomi', 'start_ms': at(tomorrow, 16), 'end_ms': at(tomorrow, 17),
     'location': 'Consultorio', 'calendar': 'tomi@example.com', 'account': 'tomi@example.com'},
    {'uid': '2:b', 'title': 'Reunión de padres', 'start_ms': soon, 'end_ms': soon + 1_800_000,
     'calendar': 'Calendario', 'account': 'tomi.outlook@example.com'},
    # All-day, the way Android stores it: midnight UTC of its date.
    {'uid': '3:c', 'title': 'Feriado', 'all_day': True, 'start_ms': utc_midnight(tomorrow),
     'end_ms': utc_midnight(tomorrow + timedelta(days=1)), 'calendar': 'tomi@example.com',
     'account': 'tomi@example.com'},
    {'title': 'no uid, so not an event'},
    {'uid': '4:d', 'title': 'x' * 5000, 'start_ms': at(today + timedelta(days=10), 9),
     'end_ms': at(today + timedelta(days=10), 10), 'calendar': 'tomi@example.com',
     'account': 'tomi@example.com'},
])
check("the phone's events are stored, the broken one dropped", r.status_code == 200 and body.get('stored') == 4, body)

r = tomi.get('/chat/calendar/events?start=tomorrow')
body = r.get_json() or {}
titles = [e['title'] for e in body.get('events', [])]
# The meeting runs from `soon` for half an hour: it is tomorrow's if any of it
# is -- started late tonight and still going after midnight counts.
meeting_days = {datetime.fromtimestamp(soon / 1000, zone).date(),
                datetime.fromtimestamp((soon + 1_800_000 - 1) / 1000, zone).date()}
# In start order: a meeting begun tonight comes before tomorrow's all-day one.
starts_tonight = datetime.fromtimestamp(soon / 1000, zone).date() < tomorrow
meeting = ['Reunión de padres'] if tomorrow in meeting_days else []
expected = (meeting + ['Feriado'] if starts_tonight else ['Feriado'] + meeting) + ['Dentista Tomi']
check("tomorrow lists tomorrow's events, from every account", titles == expected, titles)
holiday = next((e for e in body.get('events', []) if e['title'] == 'Feriado'), {})
check("an all-day event stays on its own date (not the evening before)",
      holiday.get('all_day') and holiday.get('start', '').endswith(tomorrow.isoformat()), holiday)
dentist = next((e for e in body.get('events', []) if e['title'] == 'Dentista Tomi'), {})
check("times are given in the household's time", dentist.get('start', '').endswith(f'{tomorrow.isoformat()} 16:00'),
      dentist)
check("each event says which calendar it is from", dentist.get('calendar') == 'tomi@example.com', dentist)
check("the answer says which calendars the phone has", len(body.get('calendars', [])) == 2, body.get('calendars'))

r = tomi.get('/chat/calendar/events?q=dentista')
found = [e['title'] for e in (r.get_json() or {}).get('events', [])]
check("a search finds an event by a word in it, over the coming weeks", found == ['Dentista Tomi'], found)

long = (tomi.get('/chat/calendar/events?q=xxxx').get_json() or {}).get('events', [])
check("a title is trimmed, not refused", long and len(long[0]['title']) == A.CAL_TEXT_MAX, len(long[0]['title']) if long else long)

print("\nwhose calendar it is")
r = mora.get('/chat/calendar/events?start=tomorrow')
check("another person sees none of it", r.status_code == 404, r.get_json())

print("\nthe widget")
items = (tomi.get('/chat/api/upcoming').get_json() or {}).get('items', [])
events = [i for i in items if i['kind'] == 'event']
# The widget shows the next CAL_WIDGET_HOURS: the dentist (tomorrow 16:00) is
# in it until about midnight and past its edge after that.
in_window = {'Reunión de padres'} | ({'Dentista Tomi'} if at(tomorrow, 16) <= (time.time() + A.CAL_WIDGET_HOURS * 3600) * 1000 else set())
check("the widget lists the next events", in_window <= {i['text'] for i in events}, items)
check("and nothing ten days out", not any(i['text'].startswith('xxx') for i in events), events)

print("\nthe next snapshot replaces this one")
r, body = sync(tomi, [
    {'uid': '1:a', 'title': 'Dentista Tomi', 'start_ms': at(tomorrow, 18), 'end_ms': at(tomorrow, 19),
     'calendar': 'tomi@example.com', 'account': 'tomi@example.com'},
])
titles = [(e['title'], e['start'][-5:]) for e in
          (tomi.get('/chat/calendar/events?start=tomorrow').get_json() or {}).get('events', [])]
check("an event moved on the phone is moved here, and a deleted one is gone",
      titles == [('Dentista Tomi', '18:00')], titles)

r = tomi.post('/chat/calendar/sync', json={'events': 'not a list'})
check("a malformed snapshot is refused and changes nothing", r.status_code == 400
      and (tomi.get('/chat/calendar/events?start=tomorrow').get_json() or {}).get('events'), r.get_json())

shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("all checks passed" if not failures else f"{len(failures)} FAILED: {failures}"))
raise SystemExit(1 if failures else 0)
