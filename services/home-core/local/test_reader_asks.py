"""A question from the WhatsApp or email reader comes with its answers as buttons.

Run: python local/test_reader_asks.py   (needs Flask; skips loudly without it)

"Do you recognise this purchase?" was a notice with nothing to press
(2026-12-26). What this pins:

- the answers the reader writes are the buttons, on the push and in the chat;
- without them it is yes / no, except for a question those do not answer;
- the first answer counts, once, wherever it was pressed, and only its owner's;
- it goes back to the reader that asked, on the Private profile's local model;
- while that model does not answer, the buttons come back and nothing is lost;
- the phone app already lets a notification call the address they use.
"""
import json
import os
import re
import shutil
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__))
try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-asks-")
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
A._alfred_notify = lambda username, prompt, *a, **kw: turns.append((prompt, a, kw)) or (says.pop(0) if says else None)
A.send_ntfy = lambda topic, message, **kw: pushed.append((message, kw)) or True
A._ntfy_topic = lambda username: 'topic'
A._user_watching = lambda username: False
A.ASK_RETRY_S = (0, 0)


class Now:
    """The answer's thread, run at once."""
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


def press(body, user=TOMI):
    A.threading.Thread = Now
    try:
        return client(user).post('/chat/ask-answer', json=body)
    finally:
        A.threading.Thread = real_thread


def buttons():
    return [(a['label'], json.loads(a['body']), a.get('reply', False)) for a in pushed[-1][1]['actions']]


def history(user=TOMI):
    return client(user).get('/chat/history').get_json()


def reset():
    for x in (turns, pushed, says):
        x.clear()


class Mail:
    sender_name, sender, subject = 'Bank', 'bank@bank.test', 'Purchase'


yes, no, other = (A.t_for(TOMI, k) for k in ('common.yes', 'common.no', 'chat.ask_other'))

print("\nthe answers the reader writes")
A._mail_intake_deliver(TOMI, Mail, 'ASK: ¿Reconoces la compra de $32.950? Si no, llama al banco.\n'
                       'OPTIONS: Sí, fui yo | No la reconozco', [])
got = buttons()
check("are the buttons, and a box to write in", [b[0] for b in got] == ['Sí, fui yo', 'No la reconozco', other]
      and [b[2] for b in got] == [False, False, True], got)
check("the line itself is not shown", 'OPTIONS' not in pushed[-1][0] and pushed[-1][0].endswith('banco.'), pushed[-1][0])
m = history()[-1]
check("and they are on the message in the chat", m['ask_card']['options'] == ['Sí, fui yo', 'No la reconozco']
      and m['ask_card']['state'] == 'pending' and 'OPTIONS' not in m['text'] and m['text'].startswith('📧 Bank: '), m)
kt = os.path.join(SRC, '../../proxy/android/app/src/main/java/com/chat/app/ntfy/NotifyActionReceiver.kt')
if os.path.exists(kt):
    allowed = re.search(r'ACTION_PATHS = setOf\(([^)]*)\)', open(kt, encoding='utf-8').read()).group(1)
    path = pushed[-1][1]['actions'][0]['url'].replace('https://portal.test', '')
    check("the installed phone app may call their address", f'"{path}"' in allowed, path)

print("\none tap")
ask = got[0][1]['ask']
check("somebody else's question is not theirs to answer", press(got[0][1], MORA).status_code == 404 and turns == [], turns)
says.append('SILENCE')
r = press(got[0][1])
prompt, args, kw = turns[0] if turns else ('', (), {})
check("is taken", r.status_code == 200 and r.get_json()['card']['answer'] == 'Sí, fui yo', r.get_json())
check("and goes to the reader that asked, on the local model",
      kw.get('profile') == 'private' and kw.get('scope') == 'mail-intake' and kw.get('persist') is False
      and args == (A._tasks_today().isoformat(),), (args, kw))
check("with the question and the answer", '32.950' in prompt and 'Sí, fui yo' in prompt, prompt)
check("nothing left to do: nothing more is said", len(pushed) == 1 and len(history()) == 1, pushed)
check("the card says what was answered", history()[-1]['ask_card'] == {
    'id': ask, 'options': ['Sí, fui yo', 'No la reconozco'], 'state': 'done', 'answer': 'Sí, fui yo'}, history()[-1])
r = press(got[1][1])
check("a second answer changes nothing", r.status_code == 200 and r.get_json()['card']['answer'] == 'Sí, fui yo'
      and len(turns) == 1, r.get_json())
note = A._event_context_block(TOMI, 'hola')
check("the conversation on screen is told it is dealt with", 'already answered' in note and 'Sí, fui yo' in note, note)

print("\nwithout answers written")
reset()
A._wa_scout_deliver(TOMI, 'Mora', 'ASK: ¿Te anoto el turno del 12?')
check("yes and no", [b[0] for b in buttons()] == [yes, no, other], buttons())
says.append('DONE: Te lo anoté para el 12 a las 9.')
press(buttons()[0][1])
check("what was done is told, in the chat and on the phone", pushed[-1][0] == 'Te lo anoté para el 12 a las 9.'
      and history()[-1]['text'] == '💬 Mora: Te lo anoté para el 12 a las 9.' and 'actions' not in pushed[-1][1], pushed[-1])
check("to the WhatsApp reader", turns[0][2]['scope'] == 'wa-scout', turns[0][2])
for q in ('¿Van a la clase de las 11 o a la de las 12?', '¿A qué hora te lo recuerdo?', 'Which one is yours?'):
    A._wa_scout_deliver(TOMI, 'Mora', f'ASK: {q}')
    check(f"not for: {q}", [b[0] for b in buttons()] == [other], buttons())
A._wa_scout_deliver(TOMI, 'Mora', 'ASK: ¿Cuál?\nOPTIONS: A las 11 | A las 12 | Ninguna | Otra')
check("three at most on the phone", [b[0] for b in buttons()] == ['A las 11', 'A las 12', 'Ninguna'], buttons())
check("and all of them in the chat", history()[-1]['ask_card']['options'][-1] == 'Otra', history()[-1])
A._wa_scout_deliver(TOMI, 'Mora', 'ALERT: hay agua en el garaje\nOPTIONS: Sí | No')
check("an alert is not a question", 'actions' not in pushed[-1][1] and 'OPTIONS' not in pushed[-1][0], pushed[-1])

print("\nexplained before it was answered")
reset()
A._wa_scout_deliver(TOMI, 'Mora', 'No está claro si va.\n\nASK: ¿Vas mañana?\nOPTIONS: Voy | No voy')
check("the question is not lost", pushed and pushed[-1][0] == '¿Vas mañana?' and buttons()[0][0] == 'Voy', pushed)
A._wa_scout_deliver(TOMI, 'Mora', 'Esto es importante.\nALERT: hay agua en el garaje')
check("nor an alert", pushed[-1][0] == 'hay agua en el garaje' and pushed[-1][1]['priority'] == A.NTFY_HIGH, pushed[-1])
n = len(pushed)
for quiet in ('SILENCE', 'SILENCE\nASK: ¿nada?', 'Mora pasa mañana, parece una visita.'):
    A._wa_scout_deliver(TOMI, 'Mora', quiet)
check("silence, or an explanation alone, still says nothing", len(pushed) == n, pushed[n:])

print("\nwritten in the notification")
reset()
A._wa_scout_deliver(TOMI, 'Mora', 'ASK: ¿Te lo recuerdo?')
says.append('ASK: ¿El jueves o el viernes?\nOPTIONS: El jueves | El viernes')
press({**buttons()[2][1], 'note': 'sí, pero otro día'})
check("what was typed is the answer", 'sí, pero otro día' in turns[0][0], turns)
check("and he may ask the one thing missing", [b[0] for b in buttons()] == ['El jueves', 'El viernes', other], buttons())

print("\nthe local model does not answer")
reset()
A._wa_scout_deliver(TOMI, 'Mora', 'ASK: ¿Te lo recuerdo?')
b = buttons()[0][1]
press(b)
check("asked again, and never anywhere else", len(turns) == 3 and all(k['profile'] == 'private' for _, _, k in turns), turns)
check("the person is told", len(pushed) == 2 and yes in pushed[-1][0], pushed[-1][0])
card = A._ask_rows(TOMI, [b['ask']])[b['ask']]
check("and the buttons are back", card['state'] == 'pending', card)
says.append('DONE: listo')
press(b)
check("pressed again, it is done", pushed[-1][0] == 'listo' and A._ask_rows(TOMI, [b['ask']])[b['ask']]['state'] == 'done')

print("\nthe portal stopped in the middle")
reset()
A._wa_scout_deliver(TOMI, 'Mora', 'ASK: ¿Te lo recuerdo?')
b = buttons()[0][1]
conn = A._wa_conn()
conn.execute("UPDATE reader_asks SET state = 'answering', answer = 'Sí' WHERE id = ?", (b['ask'],))
conn.close()
says.append('DONE: hecho')
A._asks_resume()
check("the answer is not lost", pushed[-1][0] == 'hecho', pushed)

print("\nthe other kind of question, as before")
A.threading.Thread = Now
A._voice_deliver = lambda *a, **kw: None
r = client(TOMI).post('/chat/ask-answer', json={'answer': 'Sí', 'question': '¿Pan?'})
A.threading.Thread = real_thread
check("still goes into the chat", r.status_code == 200 and '¿Pan?' in history()[-1]['text'], history()[-1])
check("an empty one is refused", press({'ask': b['ask'], 'answer': ' '}).status_code == 400)

prompts = A._wa_scout_prompt('Mora', False, 'x', 'today'), A._ask_prompt('Mora', 'q', 'a', 'today')
check("both readers are told to write the answers", all('OPTIONS:' in p for p in prompts))

shutil.rmtree(tmp, ignore_errors=True)
print('\nall checks passed' if not failures else f'\n{len(failures)} FAILED: {failures}')
sys.exit(1 if failures else 0)
