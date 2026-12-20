"""The phone's widget: the next reminders, and one made from a sentence or a photo.

Run: python local/test_widget_api.py   (needs Flask; skips loudly without it)

/chat/api/upcoming reads the person's reminders from their own assistant
(GET /v1/cron/upcoming) and answers an empty list, not an error, when the
assistant cannot say. /chat/api/quick-add puts the request into the person's
chat, hands it to Alfred with the photo attached, and gives back an id the
widget polls at /chat/voice/reply -- the voice overlay's contract.
"""
import os
import shutil
import sys
import tempfile
import threading
import time

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homeweb-widget-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
PROXY_SECRET = "p" * 32
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET=PROXY_SECRET,
                  DEBUG_API_KEY="d" * 32)

USER1, USER2 = "999000111", "999000222"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 1}, {"username": "%s"}]' % (USER1, USER2))

sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_tasks_db()
A.init_family_chat_db()

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


client = A.app.test_client()
H1 = {'X-Proxy-Secret': PROXY_SECRET, 'X-Proxy-User': USER1}
H2 = {'X-Proxy-Secret': PROXY_SECRET, 'X-Proxy-User': USER2}


class _Resp:
    def __init__(self, ok, body):
        self.ok, self._body = ok, body

    def json(self):
        return self._body


asked = []
answers = {'resp': _Resp(True, {'reminders': [
    {'id': 'a1', 'name': 'Dentista Tomi', 'next_run_at_ms': 1797100000000, 'recurring': False}]})}


def fake_get(url, headers=None, params=None, timeout=None, **kw):
    asked.append((url, params))
    if isinstance(answers['resp'], Exception):
        raise answers['resp']
    return answers['resp']


A.requests.get = fake_get

print("the next reminders come from the person's own assistant")
r = client.get('/chat/api/upcoming?limit=3', headers=H1)
j = r.get_json()
check("200 with the list", r.status_code == 200 and j['ok'] and j['reminders'][0]['id'] == 'a1', j)
check("and the same in the merged list, as words and a time",
      j['items'][0] == {'kind': 'reminder', 'text': 'Dentista Tomi', 'at_ms': 1797100000000,
                        'recurring': False}, j['items'])
check("asked at /v1/cron/upcoming with the limit",
      asked and asked[-1][0].endswith('/v1/cron/upcoming') and str(asked[-1][1]['limit']) == '3', asked)
answers['resp'] = A.requests.RequestException('down')
j = client.get('/chat/api/upcoming', headers=H1).get_json()
DOWN = {'ok': True, 'reminders_ok': False, 'reminders': [], 'items': []}
check("an assistant that is down is an empty list, not an error", j == DOWN, j)
answers['resp'] = _Resp(False, {})
j = client.get('/chat/api/upcoming', headers=H1).get_json()
check("one too old to list them likewise", j == DOWN, j)
j = client.get('/chat/api/upcoming', headers=H2).get_json()
check("a person with no assistant gets an empty list", j == DOWN, j)
check("a job named like a file reads as words", A._reminder_text('despertar-juana-605') == 'Despertar juana'
      and A._reminder_text('Llamar a Pili') == 'Llamar a Pili')
check("signed out is refused", A.app.test_client().get('/chat/api/upcoming').status_code == 401)

print("quick add: into the chat, to Alfred with the photo, an id to poll")
release = threading.Event()
calls = []


def fake_notify(username, prompt, day=None, **kw):
    calls.append((username, prompt, kw.get('images')))
    release.wait(10)
    return "Listo: te recuerdo el dentista el viernes a las 15:00."


A._alfred_notify = fake_notify
stored = []
real_append = A.append_user_history
A.append_user_history = lambda u, msg, day=None, space=None: stored.append((u, msg))

check("nothing at all is refused",
      client.post('/chat/api/quick-add', json={}, headers=H1).status_code == 400)
check("an image that is not a data:image URL is refused",
      client.post('/chat/api/quick-add', json={'image': 'http://x/y.png'}, headers=H1).status_code == 400)
check("signed out is refused",
      A.app.test_client().post('/chat/api/quick-add', json={'text': 'x'}).status_code == 401)

img = 'data:image/png;base64,iVBORw0KGgo='
r = client.post('/chat/api/quick-add', json={'text': 'dentista viernes 16:00', 'image': img}, headers=H1)
rid = (r.get_json() or {}).get('reply_id')
check("no CSRF token needed, an id comes back", r.status_code == 200 and rid, r.get_data(as_text=True))
check("the request is in the person's chat, marked as a photo",
      stored and stored[-1][0] == USER1 and stored[-1][1]['role'] == 'user'
      and stored[-1][1]['text'] == '📷 dentista viernes 16:00', stored)
check("202 while Alfred works", client.get(f'/chat/voice/reply?id={rid}', headers=H1).status_code == 202)
release.set()
for _ in range(50):
    r = client.get(f'/chat/voice/reply?id={rid}', headers=H1)
    if r.status_code != 202:
        break
    time.sleep(0.05)
check("then his answer", r.status_code == 200 and 'dentista' in r.get_json()['text'], r.get_json())
check("Alfred got the words and the photo",
      calls and 'dentista viernes 16:00' in calls[-1][1] and calls[-1][2] == [img], calls)
check("and was told to make a reminder", calls and 'reminder' in calls[-1][1], calls[-1][1][:80])
check("another person cannot read the answer",
      client.get(f'/chat/voice/reply?id={rid}', headers=H2).status_code == 404)

r = client.post('/chat/api/quick-add', json={'text': 'llamar a Pili mañana 10:00'}, headers=H1)
time.sleep(0.2)
check("text alone works and carries no photo", r.status_code == 200 and calls[-1][2] is None, calls[-1])

A.append_user_history = real_append
shutil.rmtree(tmp, ignore_errors=True)
print("\nall checks passed" if not failures else f"\n{len(failures)} FAILED")
raise SystemExit(1 if failures else 0)
