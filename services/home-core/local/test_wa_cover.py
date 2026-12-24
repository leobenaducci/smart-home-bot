"""Answering for the user on WhatsApp: once, knowing the conversation, and only
when an answer is needed.

Run: python local/test_wa_cover.py   (needs Flask; skips loudly without it)

2026-12-24. A friend wrote "very good summary, Alfred" and got three replies: "which
summary?", from an Alfred who could not see what he had just sent; "Tomi will
answer as soon as he can", from a check that ran every five minutes and could
not see the first one; and the same again a second after Tomi answered himself.

What this pins:
- everything Alfred sends in a chat is kept with it, and shown as his;
- a 'cover' chat is answered when the other person has been quiet for five
  minutes and the user has not answered, by the local model, once a message;
- not when it needs none, not when the user or Alfred spoke last, not when
  somebody writes while the reply is on its way;
- a message that named Alfred and was answered meanwhile is not answered twice;
- a chat is only made freer by the user's own tap.
"""
import json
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

tmp = tempfile.mkdtemp(prefix="homecore-wacover-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)
TOMI = "999000111"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}]' % TOMI)
sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_wa_db()
A.app.config['TESTING'] = True
client = A.app.test_client()
H = {'X-Proxy-Secret': 'p' * 32, 'X-Proxy-User': TOMI}
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


asked, pushed, history, says, handed = [], [], [], [], []
A._alfred_notify = lambda username, prompt, **kw: (asked.append((prompt, kw)) or (says.pop(0) if says else 'SILENCE'))
A.send_ntfy = lambda topic, message, **kw: pushed.append((message, kw))
A._ntfy_topic = lambda username: 'topic'
A._user_watching = lambda username: False
A.append_user_history = lambda username, entry, *a, **kw: history.append(entry)
A._tasks_display_name = lambda username: 'Tomi'
A._nanobot_for = lambda username: ('http://nanobot-test/v1', 'user1')
A.WA_COVER_SEND_WAIT_S = 0.5
A.t_for = lambda username, key, **kw: f'{key} {json.dumps(kw, ensure_ascii=False)}'


class _Ok:
    ok, status_code, text, content = True, 200, '', b'{}'

    def json(self):
        return {'ok': True}


meanwhile = []        # what happens between the reply being written and the gate


def assistant_post(url, json=None, **kw):
    for f in meanwhile:
        f()
    handed.append(json)
    json['allowed'] = gate(json['chat_id'], json['text']).get('allowed')
    return _Ok()


A.requests.post = assistant_post


def gate(chat_id, text, **kw):
    return client.post('/chat/whatsapp/outbound', headers=H, json={'chat_id': chat_id, 'text': text, **kw}).get_json()


NICO = '56911@lid'


def msg(text, age, chat_id=NICO, me=False, mid='', name='Nico', group=False):
    r = client.post('/chat/whatsapp/message', headers=H, json={
        'chat_id': chat_id, 'text': text, 'sender': '56911', 'name': name, 'sender_name': '' if me else 'Nico',
        'from_me': me, 'message_id': mid or f'm{time.time_ns()}', 'ts': int(time.time()) - age, 'is_group': group})
    return r.get_json()


def mode(chat_id, m):
    return client.post('/chat/whatsapp/chats', headers=H, json={'chat_id': chat_id, 'reply_mode': m})


def recent(chat_id=NICO):
    return client.get('/chat/whatsapp/recent', headers=H, query_string={'chat': chat_id}).get_json()['entries']


def run():
    for x in (asked, pushed, history, handed):
        x.clear()
    A._wa_cover_pass()


def age_all(seconds):
    conn = A._wa_conn()
    conn.execute('UPDATE wa_log SET ts = ts - ?', (seconds,))
    conn.close()


print("\nwhat Alfred sends is part of the chat")
msg('te mando 4 audios', 900)
msg('Alfred, resumilos', 800, me=True)
check("the answer to the user goes out", gate(NICO, 'Resumen: tres ideas', owner_asked=True)['allowed'] is True)
e = recent()
check("it is kept, as his", e[0]['from'] == 'Alfred' and e[0]['text'] == 'Resumen: tres ideas', e[0])
check("  the user's own words as theirs, the friend's as his", [x['from'] for x in e] == ['Alfred', 'You', 'Nico'], e)
check("  nothing claims to say whether it was answered", 'replied_at' not in e[0], e[0])
r = client.post('/chat/whatsapp/message', headers=H, json={
    'chat_id': NICO, 'text': 'Resumen: tres ideas', 'from_me': True, 'by_alfred': True, 'message_id': 'echo'}).get_json()
check("and once, when WhatsApp sends it back", r['stored'] is False and len(recent()) == 3, r)
gate(NICO, '', owner_asked=True, files=['plano.pdf'])
check("a file he sent is there by its name", 'plano.pdf' in recent()[0]['text'], recent()[0])
check("a message that was not let out is not there",
      gate(NICO, 'nadie lo pidió')['allowed'] is False and 'nadie' not in str(recent()))

print("\nsomebody was left waiting")
check("the mode is one the page can set", mode(NICO, 'cover').status_code == 200)
run()
check("nothing is asked when Alfred spoke last", asked == [], asked)
msg('¿a qué hora sale el tren?', 100)
run()
check("nor before five minutes", asked == [], asked)
age_all(300)
says.append('SEND: El último sale a las 23:10\nWHY: pregunta la hora del tren')
run()
prompt, kw = asked[0] if asked else ('', {})
check("then he is asked, once", len(asked) == 1, len(asked))
check("  on the house's own model, in a turn of its own", kw.get('profile') == 'private' and kw.get('scope') == 'wa-cover', kw)
check("  knowing the conversation and who said what",
      'You: Alfred, resumilos' in prompt and 'Alfred, for You: Resumen: tres ideas' in prompt
      and prompt.index('(waiting for an answer)') < prompt.index('¿a qué hora sale'), prompt)
check("  whether it needs an answer at all", 'NEED an answer' in prompt and 'When in doubt, no' in prompt)
check("  and never to share anything personal", 'never share personal or family information' in prompt)
check("the reply goes out as written", handed == [{'chat_id': NICO, 'text': 'El último sale a las 23:10', 'allowed': True}], handed)
check("the user is told what was said", history and 'El último sale' in history[0]['text'], history)
check("and it is in the chat", recent()[0]['from'] == 'Alfred' and '23:10' in recent()[0]['text'], recent()[0])
age_all(400)
run()
check("it is not answered again", asked == [], asked)

print("\nit does not need one")
msg('muy bueno el resumen Alfred, muy bien 10', 400)
run()
check("he is asked, and says nothing", len(asked) == 1 and handed == [] and history == [], (asked, handed))
run()
check("once: the same message is not judged every pass", asked == [], asked)
says.append('Claro, le digo que gracias')
msg('jaja', 400)
run()
check("anything but the two answers is silence", handed == [] and history == [], (handed, history))

print("\nthe user answered")
msg('¿vienes el sábado?', 500)
msg('sí, a las 9', 400, me=True)
run()
check("then nobody is asked", asked == [], asked)
msg('¿llevo algo?', 400)
says.append('SEND: Tomi te dice cuando pueda\nWHY: pregunta si lleva algo')
meanwhile.append(lambda: msg('hielo', 0, me=True))
run()
check("answering while the reply is on its way stops it",
      handed and handed[0]['allowed'] is False and history == [] and recent()[0]['text'] == 'hielo', (handed, recent()[0]))
meanwhile[:] = [lambda: msg('ah, y a qué hora', 0)]
msg('¿cuánto hielo?', 400)
says.append('SEND: Tomi te dice cuando pueda\nWHY: x')
run()
check("so does the other person writing more", handed[0]['allowed'] is False and history == [], handed)
meanwhile.clear()
age_all(400)
says.append('SEND: Dos bolsas y a las nueve lo ve Tomi\nWHY: x')
run()
check("and it is all looked at together when they stop",
      len(asked) == 1 and '¿cuánto hielo?' in asked[0][0] and 'a qué hora' in asked[0][0] and handed[0]['allowed'], handed)

print("\nnamed, and answered meanwhile")
msg('Alfred, ¿qué día es hoy?', 400, mid='named')
says.append('SEND: Hoy es jueves\nWHY: pregunta el día')
run()
check("the one he left is answered for him", handed and handed[0]['allowed'] is True, handed)
check("the turn that message started does not answer it again",
      gate(NICO, 'Es jueves', answers='named')['allowed'] is False)
msg('Alfred, ¿y mañana?', 1, mid='named2')
check("but a new one is answered straight away", gate(NICO, 'Viernes', answers='named2')['allowed'] is True)

print("\nonly the user can answer")
mode('mora@lid', 'cover')
msg('hola', 9000, chat_id='mora@lid', name='Mora')
mode('mora@lid', 'cover')
msg('¿vienes el sábado?', 400, chat_id='mora@lid', name='Mora')
says.append('LATER: es\nWHY: pregunta por el sábado')
run()
later = handed[0]['text'] if handed else ''
check("the words are the house's, with no reason made up", 'Tomi' in later and ('cover_later' in later or later == 'Tomi te responde en cuanto pueda.'), handed)
check("  and the user knows what is waiting for them", history and 'pregunta por el sábado' in history[0]['text'], history)
msg('dale, ¿pero vienes o no?', 400, chat_id='mora@lid', name='Mora')
says.append('LATER: es\nWHY: insiste')
run()
check("it is said once", len(asked) == 1 and handed == [] and history == [], handed)
msg('sí, voy', 500, chat_id='mora@lid', me=True, name='Mora')
msg('¿y qué llevas?', 400, chat_id='mora@lid', name='Mora')
says.append('Pregunta algo suyo.\n\nLATER: es')
run()
check("until the user has written there again; thinking aloud first is no matter", len(handed) == 1, handed)
check("a turn about somebody else's chat is not told the user's language",
      'scope == WA_COVER_SCOPE' in open('app.py', encoding='utf-8').read())

msg('me siento muy mal, estoy solo', 400, chat_id='mora@lid', name='Mora')
says.append('ALERT\nWHY: Mora se siente mal')
run()
check("somebody who is unwell is not told to wait: nothing is sent, the reader alerts the user",
      len(asked) == 1 and handed == [] and '"ALERT" when any of it is about health' in asked[0][0], handed)

print("\nthe model is not there")
msg('¿estás?', 400)
says.append(A.WA_SCOUT_LOCAL_DOWN + '; nothing was sent')
run()
says.append('SEND: Tomi te responde cuando pueda\nWHY: x')
run()
check("the message is kept for the next pass", len(asked) == 1 and handed and handed[0]['allowed'], (asked, handed))
msg('¿sigues ahí?', A.WA_COVER_MAX_AGE_S + 60)
run()
check("but not for ever", asked == [], asked)

print("\nit could not go out")
real_post, A.requests.post = A.requests.post, lambda url, json=None, **kw: _Ok()      # the bridge never asks
msg('¿me prestas la escalera?', 400)
says.append('SEND: Tomi te dice luego\nWHY: pide la escalera')
run()
A.requests.post = real_post
check("then it waits for the user's yes, with its words",
      len(history) == 1 and history[0].get('wa_draft') and 'Tomi te dice luego' in history[0]['text'], history)
conn = A._wa_conn()
conn.executemany("INSERT INTO wa_drafts (username, chat_id, text, created, state, changed, after_id) VALUES (?,?,?,?,'sent',?,1)",
                 [(TOMI, NICO, f't{i}', 1, int(time.time())) for i in range(A.WA_COVER_PER_DAY)])
conn.close()
msg('¿y el martillo?', 400)
says.append('SEND: Tomi te dice luego lo del martillo\nWHY: pide el martillo')
run()
check("past the day's limit it asks too", handed == [] and len(history) == 1 and history[0].get('wa_draft'), history)

print("\nwhich chats")
GROUP = '1203@g.us'
msg('¿alguien trae pan?', 400, chat_id=GROUP, name='Vecinos', group=True)
mode(GROUP, 'cover')
msg('¿alguien trae hielo?', 400, chat_id=GROUP, name='Vecinos', group=True)
run()
check("a group is not answered by the clock", asked == [], asked)
check("  but is when he is named", gate(GROUP, 'Hola')['allowed'] is True)
msg('¿estás?', 400, chat_id='paula@lid', name='Paula')
run()
check("nor a chat nobody set so", asked == [], asked)
mode('paula@lid', 'cover')
run()
check("setting it does not answer what was there before", asked == [], asked)

print("\nonly the user makes a chat freer")
HA = {'X-Proxy-Secret': A._proxy_user_token(TOMI), 'X-Proxy-User': TOMI}      # as their assistant calls
history.clear()
msg('hola', 10, chat_id='juana@lid', name='Juana')


def assistant(chat_id, m):
    return client.post('/chat/whatsapp/chats', headers=HA, json={'chat_id': chat_id, 'reply_mode': m})


j = assistant('juana@lid', 'cover').get_json()
check("asked by the assistant, nothing changes", j.get('asked') is True and j['reply_mode'] == 'off', j)
card = next((h for h in history if h.get('wa_mode')), {})
check("  the user gets the question, with what the tap will save",
      card.get('wa_mode') == {'chat_id': 'juana@lid', 'mode': 'cover'} and 'Juana' in card.get('text', ''), history)
check("  by name too", assistant('juana', 'cover').get_json().get('chat_id') == 'juana@lid')
r = assistant('Nico', 'ask').get_json()
check("  stricter is simply done", r.get('ok') is True and r.get('reply_mode') == 'ask', r)
check("  and a chat nobody has is an error", assistant('nadie', 'cover').status_code == 404)
st = A._wa_mode_states(TOMI, [card, {'role': 'user', 'text': 'x'}, {**card, 'ts': 1}])
check("the card is a question while it is one", st[0]['wa_mode_state'] == '' and st[2]['wa_mode_state'] == 'off', st)
mode('juana@lid', 'cover')
check("  and done once the chat is so", A._wa_mode_states(TOMI, [card])[0]['wa_mode_state'] == 'on')

print("\napproving what already went out")
mode('juana@lid', 'ask')
gate('juana@lid', 'Hola Juana', owner_asked=True)
r = client.post('/chat/whatsapp/approve', headers=H, json={'chat_id': 'juana@lid'}).get_json()
check("says what went out", r.get('already_sent') == 'Hola Juana', r)
history.clear()
A._wa_approval_watch(TOMI, 'juana@lid', 'Juana', int(time.time()) + r['expires_in'], wait=0)
conn = A._wa_conn()
until = conn.execute("SELECT approved_until FROM wa_chats WHERE chat_id = 'juana@lid'").fetchone()[0]
conn.close()
A._wa_approval_watch(TOMI, 'juana@lid', 'Juana', until, wait=0)
check("and nobody is told it did not", history == [], history)

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} failure(s)")
    raise SystemExit(1)
print("WhatsApp answers for the user: once, in context, and only when needed.")
