"""At a supermarket, the widget leads with the shopping list.

Run: python local/test_shop_widget.py   (needs Flask; skips loudly without it)

A saved place can be marked `shop`. The phone already reports entering and
leaving saved places (geofences); while the last event for a person is
"entered a shop", /chat/api/upcoming puts the list's open items first, one row
each, the overflow folded into the last row. Anywhere else, or with an empty
list, nothing changes.
"""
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

tmp = tempfile.mkdtemp(prefix="homecore-shop-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)

TOMI, MORA = "999000111", "999000222"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}, {"username": "%s", "nanobot_id": 3}]' % (TOMI, MORA))

sys.path.insert(0, dst)
import app as A  # noqa: E402

for init in ('init_geo_db', 'init_grocery_db', 'init_calendar_db', 'init_family_chat_db', 'init_tasks_db'):
    getattr(A, init)()
A._upcoming_reminders = lambda username, limit: []

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


def client(login):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s['user'] = login
        s['csrf_token'] = 'tok'
    c.environ_base['HTTP_X_CSRF_TOKEN'] = 'tok'
    return c


def where(login, place_id, transition):
    conn = A._geo_conn()
    conn.execute('INSERT OR REPLACE INTO user_whereabouts (user, place_id, place_name, transition, at) '
                 'VALUES (?,?,?,?,?)', (login, place_id, '', transition, int(time.time())))
    conn.close()


def buy(*names):
    conn = A._grocery_conn()
    for n in names:
        conn.execute("INSERT INTO grocery_items (name, name_key, category, status, added_by, added_at) "
                     "VALUES (?,?,?,?,?,?)", (n, n.casefold(), 'otros', 'pending', TOMI, int(time.time())))
    conn.close()


tomi = client(TOMI)
A._geo_notify_sync_all = lambda: None
super_id = tomi.post('/geo/api/places', json={'name': 'Súper', 'lat': -33.1, 'lng': -70.1}).get_json()['id']
casa_id = tomi.post('/geo/api/places', json={'name': 'Casa', 'lat': -33.2, 'lng': -70.2}).get_json()['id']

print("\nmarking a place")
r = tomi.post(f'/geo/api/places/{super_id}/shop', json={'shop': True})
check("a place can be marked a supermarket", r.status_code == 200, r.get_json())
places = {p['name']: p for p in tomi.get('/geo/api/places').get_json()['places']}
check("and the list says so", places['Súper']['shop'] and not places['Casa']['shop'], places)
tomi.post('/geo/api/places', json={'name': 'Súper', 'lat': -33.11, 'lng': -70.11})
places = {p['name']: p for p in tomi.get('/geo/api/places').get_json()['places']}
check("re-saving its coordinates keeps the mark", places['Súper']['shop'], places)


def upcoming(c):
    return c.get('/chat/api/upcoming?limit=5').get_json()


print("\nthe widget")
buy('Leche', 'Pan')
where(TOMI, casa_id, 'enter')
check("at home, no shopping rows", not any(i['kind'] == 'grocery' for i in upcoming(tomi)['items']))
where(TOMI, super_id, 'enter')
u = upcoming(tomi)
check("at the supermarket, the list comes first",
      [i['text'] for i in u['items'][:2]] == ['Leche', 'Pan'] and u.get('at_shop'), u)
where(TOMI, super_id, 'exit')
check("and leaving puts it away", not upcoming(tomi).get('at_shop'))

print("\nmore than fits")
buy('Arroz', 'Café', 'Huevos', 'Yerba')
where(TOMI, super_id, 'enter')
rows = [i['text'] for i in upcoming(tomi)['items']]
check("five rows, the last holding the rest", len(rows) == 5 and rows[4].count(',') == 1, rows)

print("\nsomeone else")
where(MORA, casa_id, 'enter')
check("only the person at the shop sees it", not upcoming(client(MORA)).get('at_shop'))

shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("all checks passed" if not failures else f"{len(failures)} FAILED: {failures}"))
raise SystemExit(1 if failures else 0)
