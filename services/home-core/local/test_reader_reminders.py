"""A reminder the WhatsApp or email reader asks for is set by the portal.

Run: python local/test_reader_reminders.py   (needs Flask; skips loudly without it)

The readers' model has no reminder tool, and was told to use one (2026-12-27).
What this pins:

- its REMIND line sets one, and what the person is told is what was set;
- without a moment that can be used nothing is claimed: they are asked when;
- one they have already is not set or told twice;
- it rings once, with its buttons, and no model takes part;
- the buttons drop it, end it or put it off, only for its owner; what is typed
  goes to the reader, whose new line replaces it;
- its words never go to the model of the everyday chat.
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

tmp = tempfile.mkdtemp(prefix="homecore-rem-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
_i18n = os.path.join(SRC, "..", "..", "..", "i18n")
if not os.path.isdir(os.path.join(dst, "i18n")) and os.path.isdir(_i18n):
    shutil.copytree(_i18n, os.path.join(dst, "i18n"))
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  HOMECORE_PUBLIC_URL="https://portal.test")
TOMI, MORA = "999000111", "999000222"
with open("users.json", "w", encoding="utf-8") as f:
    json.dump([{"username": u, "nanobot_id": i, "password": "x"} for i, u in ((2, TOMI), (3, MORA))], f)
sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_wa_db()
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


turns, pushed, says = [], [], []
A._alfred_notify = lambda username, prompt, *a, **kw: turns.append((prompt, kw)) or (says.pop(0) if says else None)
A.send_ntfy = lambda topic, message, **kw: pushed.append((message, kw)) or True
A._ntfy_topic = lambda username: 'topic'
A._user_watching = lambda username: False
A._upcoming_reminders = lambda username, limit: [{'name': 'Pagar la luz', 'next_run_at_ms': 1893495600000}]
A.ASK_RETRY_S = (0, 0)


class Now:
    def __init__(self, target=None, args=(), **kw):
        self.go = lambda: target(*args)

    def start(self):
        self.go()


real_thread = A.threading.Thread


def client(user):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s['user'] = user
    return c


def press(ask, answer, user=TOMI):
    A.threading.Thread = Now
    try:
        return client(user).post('/chat/ask-answer', json={'ask': ask, 'answer': answer}).status_code
    finally:
        A.threading.Thread = real_thread


def rows():
    conn = A._wa_conn()
    try:
        return conn.execute('SELECT text, at, state FROM reader_reminders ORDER BY id').fetchall()
    finally:
        conn.close()


def due(n):
    conn = A._wa_conn()
    conn.execute('UPDATE reader_reminders SET at = ? WHERE id = ?', (int(time.time()) - 5, n))
    conn.close()


def last_ask():
    return json.loads(pushed[-1][1]['actions'][0]['body'])['ask']


def history():
    return client(TOMI).get('/chat/history').get_json()


def reset():
    for x in (turns, pushed, says):
        x.clear()


T = lambda k: A.t_for(TOMI, f'chat.reader_rem.{k}')  # noqa: E731
day = datetime.now(A.TASKS_TZ) + timedelta(days=4)
stamp = day.strftime('%Y-%m-%d')
at11 = int(day.replace(hour=11, minute=0, second=0, microsecond=0).timestamp())

print("\nwhat the reader is told")
for name, prompt in (('whatsapp', A._wa_scout_prompt('Mora', False, 'x', 'today', have=A._reader_have(TOMI))),
                     ('answer', A._ask_prompt('Mora', 'q?', 'yes', 'today', A._reader_have(TOMI)))):
    check(f"{name}: how a reminder is asked for", 'REMIND: YYYY-MM-DD HH:MM | what' in prompt, prompt[-900:])
    check(f"{name}: no tool it has not got", 'reminder tool' not in prompt)
    check(f"{name}: the ones they have", 'Pagar la luz' in prompt)

print("\none is set")
verdict = A._wa_scout_deliver(TOMI, 'Asado', f'CREATED: La parrilla chica es para el cordero\n'
                              f'REMIND: {stamp} 11:00 | Apartar la parrilla chica para el cordero')
check("by the portal", verdict == 'created' and rows() == [('Apartar la parrilla chica para el cordero', at11, 'pending')],
      (verdict, rows()))
check("told with when it rings, not with the line itself", '11:00' in pushed[-1][0] and 'REMIND' not in pushed[-1][0]
      and pushed[-1][0].startswith('La parrilla'), pushed[-1])
check("with a button to drop it and a box to change it",
      [a['label'] for a in pushed[-1][1]['actions']] == [T('drop'), A.t_for(TOMI, 'chat.ask_other')], pushed[-1])
first = last_ask()
items = client(TOMI).get('/chat/api/upcoming').get_json()['items']
check("it is on the widget", any('parrilla' in i['text'] and i['at_ms'] == at11 * 1000 for i in items), items)
check("the reader sees it next time", 'parrilla' in A._reader_have(TOMI) and 'parrilla' not in A._reader_have(MORA))

print("\nthe same again")
reset()
check("is neither set nor told", A._wa_scout_deliver(TOMI, 'Asado', f'CREATED: x\nREMIND: {stamp} 11:00 | apartar la '
      'parrilla chica para el cordero') == 'nothing' and len(rows()) == 1 and pushed == [], (rows(), pushed))

print("\nsaid but not usable")
for bad in ('CREATED: reunión el jueves', 'CREATED: reunión\nREMIND: 2020-01-01 10:00 | reunión',
            'CREATED: reunión\nREMIND: 2027-02-31 10:00 | reunión', 'CREATED: reunión\nREMIND: el jueves | reunión'):
    reset()
    verdict = A._wa_scout_deliver(TOMI, 'Colegio', bad)
    check(f"nothing is claimed, they are asked when ({bad[-34:]!r})", verdict == 'asked' and len(rows()) == 1
          and pushed[-1][0].endswith(T('when')) and pushed[-1][1]['tags'] == 'question', (verdict, pushed))
    check("and the line is not shown", 'REMIND' not in pushed[-1][0], pushed[-1][0])
says.append(f'DONE: te lo recuerdo\nREMIND: {stamp} 09:00 | Reunión a las 10')
press(last_ask(), 'el jueves a las 9')
check("their answer sets it", rows()[-1][0] == 'Reunión a las 10' and len(rows()) == 2, rows())
check("on the house's own model", turns[-1][1]['profile'] == 'private', turns[-1][1])

print("\nthe line anywhere in the answer")
reset()
A._wa_scout_deliver(TOMI, 'Pili', f'I will set it.\n**REMIND:** {stamp} 08:30 | Llamar a Pili\nCREATED: llamar a Pili')
check("before what it says", rows()[-1][0] == 'Llamar a Pili' and pushed[-1][0].startswith('llamar a Pili ⏰'), (rows(), pushed))
reset()
A._wa_scout_deliver(TOMI, 'Pili', f'ALERT: Pili está enferma\nREMIND: {stamp} 08:40 | Preguntar por Pili')
check("under an alert: both are told", [p[1]['tags'] for p in pushed] == ['warning', 'calendar'], pushed)
reset()
n = len(rows())
A._wa_scout_deliver(TOMI, 'Pili', f'ASK: ¿Vas el jueves?\nOPTIONS: Sí | No\nREMIND: {stamp} 08:50 | ir')
check("under a question: nothing yet", len(rows()) == n and 'REMIND' not in pushed[-1][0], (rows(), pushed))
A._wa_scout_deliver(TOMI, 'Pili', f'SILENCE\nREMIND: {stamp} 08:50 | ir')
check("under a silence: nothing", len(rows()) == n, rows())

print("\nan email's")
reset()


class Mail:
    sender_name, sender, subject = 'Colegio', 'colegio@school.test', 'Matrícula'


A._mail_intake_deliver(TOMI, Mail, f'CREATED: pagar la matrícula\nREMIND: {stamp} 10:15 | Pagar la matrícula', ['a.pdf'])
check("is set too", rows()[-1][0] == 'Pagar la matrícula' and '10:15' in pushed[-1][0], (rows(), pushed))

print("\nchanging it")
reset()
says.append(f'DONE: te lo cambio\nREMIND: {stamp} 12:30 | Apartar la parrilla chica para el cordero')
check("somebody else cannot", press(first, T('drop'), MORA) == 404 and rows()[0][2] == 'pending')
press(first, 'mejor a las 12:30')
check("what is typed goes to the reader with the reminder", 'Apartar la parrilla' in turns[-1][0]
      and 'mejor a las 12:30' in turns[-1][0] and 'replaces' in turns[-1][0], turns)
check("and its new line replaces it", rows()[0][1] == at11 + 5400 and rows()[0][2] == 'pending'
      and '12:30' in pushed[-1][0], (rows()[0], pushed))
second = last_ask()
reset()
says.append('DONE: listo, no te lo recuerdo\nREMIND: none')
press(second, 'cancélalo')
check("or drops it", rows()[0][2] == 'gone' and 'REMIND' not in pushed[-1][0], (rows()[0], pushed))

print("\nit rings")
reset()
due(2)
check("once", A._reminders_ring() == 1 and A._reminders_ring() == 0 and rows()[1][2] == 'rung', rows())
check("with no model", turns == [], turns)
check("like a reminder, with its buttons", pushed[-1][1]['tags'] == 'alarm_clock' and 'Reunión a las 10' in pushed[-1][0]
      and [a['label'] for a in pushed[-1][1]['actions']][:2] == [T('done'), T('later')], pushed)
m = history()[-1]
check("and in the chat", m['ask_card']['options'] == [T('done'), T('later')] and '⏰ Reunión' in m['text'], m)
press(last_ask(), T('later'))
check("later is a quarter of an hour", rows()[1][2] == 'pending' and 850 < rows()[1][1] - time.time() < 910
      and turns == [], rows()[1])
due(2)
A._reminders_ring()
press(last_ask(), T('done'))
check("done is done", rows()[1][2] == 'done' and A._reminders_ring() == 0 and turns == [], rows()[1])

print("\nits words stay in the house")
block = A._event_context_block(TOMI, 'ya lo hice')
check("not in what the everyday chat is told", 'Reunión a las 10' not in block and 'matrícula' not in block
      and 'buttons under it' in block, block)
line = A._reader_reminders_line(TOMI, '¿qué recordatorios tengo?', None)
check("which knows there are some, and no more", 'they have ' in line and 'matrícula' not in line, line)
private = A._reader_reminders_line(TOMI, '¿qué recordatorios tengo?', A.PRIVATE_SPACES[0])
check("Private is told them", 'Pagar la matrícula' in private, private)
check("and nobody when it does not come up", A._reader_reminders_line(TOMI, 'hola', None) == ''
      and A._reader_reminders_line(MORA, 'mis recordatorios', None) == '')

shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("all passed" if not failures else f"{len(failures)} failed: {failures}"))
raise SystemExit(1 if failures else 0)
