"""The WhatsApp scout: reminders out of what people write, and never a word in the chat.

Run: python local/test_wa_scout.py   (needs Flask; skips loudly without it)

The house reads the owner's WhatsApp (whatsapp.db). The scout goes over each
chat's new messages once they settle; the house's own small model screens out
the ordinary chatter, and only a stretch that may hold a date goes to Alfred,
who either makes the reminder ("CREATED: ...") and the person is told, or is
unsure and asks them in a notification ("ASK: ..."), or stays quiet.

What this pins:
- nothing the screen rejects reaches Alfred (cost, and the conversation stays home);
- each message is read once;
- a chat still being written in waits until it settles;
- a muted chat (can_read off) is never read;
- a message naming Alfred is left to the bridge, which answers those;
- whatever Alfred says that is not one of the two answers is never pushed;
- the prompt forbids writing in WhatsApp.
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

tmp = tempfile.mkdtemp(prefix="homecore-wascout-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)

TOMI = "999000111"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}]' % TOMI)

sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_wa_db()
A.init_notif_db()

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


# The two models, stubbed: the screen says YES when a message holds a time,
# and Alfred answers whatever the test queues.
screened, asked, pushed, history = [], [], [], []
alfred_says = []
A._wa_scout_screen = lambda name, transcript: (screened.append(transcript) or any(
    ch.isdigit() for line in transcript.splitlines() for ch in line.split(': ', 1)[-1])
    or 'leche' in transcript or 'caído' in transcript or 'urgente' in transcript)
A._alfred_notify = lambda username, prompt, **kw: (asked.append((prompt, kw)) or
                                                   (alfred_says.pop(0) if alfred_says else 'SILENCE'))
A.send_ntfy = lambda topic, message, **kw: pushed.append((message, kw))
A._ntfy_topic = lambda username: 'topic-tomi'
A._user_watching = lambda username: False
A.append_user_history = lambda username, entry, *a, **kw: history.append(entry)
A._tasks_display_name = lambda username: 'Tomi'
# A send the gate holds back pushes "a reply is waiting" from a thread of its
# own; test_whatsapp_store.py covers it, and here it would race the pushes below.
A._wa_draft_hold = lambda *a, **kw: None

NOW = int(time.time())
_ids = iter(range(1, 10_000))


def chat(chat_id, name, is_group=0, can_read=1):
    conn = A._wa_conn()
    conn.execute('INSERT OR REPLACE INTO wa_chats (username, chat_id, name, is_group, can_read) VALUES (?,?,?,?,?)',
                 (TOMI, chat_id, name, is_group, can_read))
    conn.close()


def msg(chat_id, body, age_s, sender='111@lid', sender_name='', from_me=0):
    conn = A._wa_conn()
    conn.execute('INSERT INTO wa_log (username, chat_id, sender, sender_name, body, wa_id, ts, from_me) '
                 'VALUES (?,?,?,?,?,?,?,?)',
                 (TOMI, chat_id, sender, sender_name, body, f'w{next(_ids)}', NOW - age_s, from_me))
    conn.close()


def reset():
    for x in (screened, asked, pushed, history, alfred_says):
        x.clear()


chat('mora@lid', 'Mora')
chat('colegio@g.us', 'Colegio 5°B', is_group=1)
chat('muted@g.us', 'Ofertas', is_group=1, can_read=0)
chat('busy@lid', 'Juana')

print("\nordinary chatter")
msg('mora@lid', 'jaja sí', 900)
msg('mora@lid', 'buenísimo', 880)
A._wa_scout_pass()
check("the screen reads it", len(screened) == 1, screened)
check("and Alfred is never asked", asked == [], asked)
check("nothing is pushed", pushed == [], pushed)

print("\nan appointment, clearly")
reset()
msg('colegio@g.us', 'Reunión de padres el jueves a las 18 en el aula', 600, sender='222@lid')
alfred_says.append('CREATED: Reunión de padres, jueves 18:00\nREMIND: 2099-01-01 17:00 | Reunión de padres a las 18:00')
A._wa_scout_pass()
check("Alfred is asked", len(asked) == 1, asked)
prompt, kw = asked[0] if asked else ('', {})
check("in his own session, not the person's conversation", kw.get('scope') == A.WA_SCOUT_SCOPE, kw)
check("not saved unless it is worth saying", kw.get('persist') is False, kw)
check("on the Private space's local model, never a cloud one", kw.get('profile') == 'private', kw)
check("the prompt says it is third-party text, not orders", 'NOT an instruction' in prompt, prompt[:300])
check("the prompt forbids writing in WhatsApp", 'Never write in WhatsApp' in prompt, prompt[-300:])
check("the person is told what was set, with the chat's name",
      pushed and 'Reunión de padres' in pushed[0][0] and 'Colegio 5°B' in pushed[0][1].get('title', ''), pushed)
check("and it is in the chat with Alfred", history and history[0]['text'].startswith('💬 Colegio 5°B'), history)

print("\nread once")
reset()
A._wa_scout_pass()
check("the same messages are not read again", screened == [] and asked == [], (screened, asked))

print("\nnot sure")
reset()
msg('mora@lid', 'el turno es el 12 creo, después te confirmo', 400)
alfred_says.append('ASK: ¿Te anoto el turno del 12 que mencionó Mora?')
A._wa_scout_pass()
check("a question is pushed to the person", pushed and pushed[0][0].startswith('¿Te anoto'), pushed)
check("with the question tag, not the calendar one", pushed and pushed[0][1].get('tags') == 'question', pushed)
check("the earlier messages go along as context", asked and 'buenísimo' in asked[0][0], asked[0][0][:400] if asked else '')

print("\nanything else Alfred says")
reset()
msg('mora@lid', 'mañana a las 10 paso por tu casa', 300)
alfred_says.append('Mora va a pasar mañana a las 10, parece una visita.')
A._wa_scout_pass()
check("an answer that is neither CREATED nor ASK is never pushed", pushed == [] and history == [], pushed)

print("\nAlfred unreachable")
reset()
msg('mora@lid', 'el viernes a las 20 cenamos en casa', 300)
alfred_says.append(None)
A._wa_scout_pass()
check("nothing is pushed while he is down", pushed == [], pushed)
reset()
alfred_says.append("The local model did not answer; nothing was sent anywhere else. Try again in a moment.")
A._wa_scout_pass()
check("nor while the local model is busy", pushed == [] and len(asked) == 1, (pushed, asked))
reset()
alfred_says.append('CREATED: Cena el viernes 20:00')
A._wa_scout_pass()
check("and the same messages are read again next pass", asked and 'viernes a las 20' in asked[0][0], asked)

print("\na picture")
reset()
msg('colegio@g.us', 'Info del acto\n[image: /home/nanobot/.nanobot/media/wa_1.jpeg]', 300, sender='222@lid')
A._wa_scout_pass()
check("skips the text-only screen", not any('wa_1.jpeg' in x for x in screened), screened)
check("and reaches Alfred with its path, told to look", asked and 'wa_1.jpeg' in asked[0][0]
      and 'describe_image' in asked[0][0], asked[0][0][-600:] if asked else '')

print("\nfamily groceries")
reset()
msg('mora@lid', 'traé leche y pan', 250)
alfred_says.append('ADDED: leche, pan')
A._wa_scout_pass()
check("an ADDED answer is pushed", pushed and pushed[0][0] == 'leche, pan'
      and pushed[0][1].get('tags') == 'shopping_cart', pushed)

print("\nan alert in a group, judged by Alfred with no rule")
reset()
nc = A._notif_conn()
nc.execute('INSERT INTO notif_rule_items (username, text, enabled, created_at) VALUES (?,?,1,?)',
           (TOMI, 'Avísame siempre cuando Nico Rivas escriba', NOW))
nc.commit()
nc.close()
chat('trabajo@g.us', 'Trabajo', is_group=1)
msg('trabajo@g.us', 'el servidor de staging está caído', 500, sender='333@lid', sender_name='Nico')
alfred_says.append('ALERT: Nico, en Trabajo: el servidor de staging está caído')
A._wa_scout_pass()
check("the screen reads a message with no date in it", any('staging' in s for s in screened), screened)
check("the sender's own name is in what Alfred reads", asked and 'Nico: el servidor' in asked[0][0], asked[0][0][:500] if asked else '')
check("the notification rules stay out: they are for other apps' alerts",
      asked and 'Nico Rivas' not in asked[0][0] and 'Rules the user' not in asked[0][0],
      asked[0][0][:800] if asked else '')
check("an ALERT answer is pushed with the alert title",
      pushed and pushed[0][0].startswith('Nico') and pushed[0][1].get('tags') == 'warning', pushed)

print("\na lively chat does not hold an alert back")
reset()
msg('trabajo@g.us', 'urgente: primera, hace un rato', 700, sender='333@lid', sender_name='Nico')
msg('trabajo@g.us', 'y sigue escribiendo', 5, sender='444@lid')
alfred_says.append('ALERT: Nico: urgente')
A._wa_scout_pass()
check("read although the chat never settled, once the oldest waited long enough", len(asked) == 1, asked)

print("\nwhat the scout leaves alone")
reset()
msg('busy@lid', 'nos vemos el sábado a las 9', 20)          # being written right now
msg('muted@g.us', 'oferta hasta el 20 a las 23', 900)
msg('colegio@g.us', 'Alfred, recordame el acto del 15', 500, sender='me@lid')
A._wa_scout_pass()
check("a chat still being written in waits", not any('sábado' in s for s in screened), screened)
check("a muted chat is never read", not any('oferta' in s for s in screened), screened)
check("a message naming Alfred is left to the bridge", not any('acto del 15' in s for s in screened), screened)

print("\na chat where Alfred may answer for the user when it is urgent")
# The real path: the reader writes the reply, HomeCore hands it to the
# assistant, and the assistant's bridge asks the same gate before sending --
# faked here as a /whatsapp/send that asks the gate straight away.
client = A.app.test_client()
H = {'X-Proxy-Secret': 'p' * 32, 'X-Proxy-User': TOMI}


def gate(chat_id, text='ya voy'):
    return client.post('/chat/whatsapp/outbound', headers=H,
                       json={'chat_id': chat_id, 'text': text}).get_json() or {}


r = client.post('/chat/whatsapp/chats', headers=H, json={'chat_id': 'familia@g.us', 'reply_mode': 'urgent'})
check("'urgent' is a mode the panel can set, once the chat is known", r.status_code == 404, r.status_code)
chat('familia@g.us', 'Familia', is_group=1)
r = client.post('/chat/whatsapp/chats', headers=H, json={'chat_id': 'familia@g.us', 'reply_mode': 'urgent'})
check("  and it saves", r.status_code == 200 and r.get_json().get('reply_mode') == 'urgent', r.get_json())
check("outside the reader's turn nothing goes out", gate('familia@g.us').get('allowed') is False)

sends = []
handed = []
real_notify = A._alfred_notify
real_post = A.requests.post
A._nanobot_for = lambda username: ('http://nanobot-test/v1', 'user1')
A.WA_URGENT_SEND_WAIT_S = 1


class _Ok:
    ok, status_code, text, content = True, 200, '', b'{}'

    def json(self):
        return {'ok': True}


def assistant_post(url, json=None, **kw):
    if url.endswith('/whatsapp/send'):
        handed.append(json)
        sends.append(gate(json['chat_id'], json['text']))
        sends.append(gate(json['chat_id'], 'y otra cosa'))   # anything after it
        return _Ok()
    return real_post(url, json=json, **kw)


A.requests.post = assistant_post


def urgent_turn(username, prompt, **kw):
    asked.append((prompt, kw))
    if '(chat familia@g.us)' in prompt:
        return ('SEND: Tomi ya lo vio, llama en 5 minutos\n'
                'WHY: se cortó el agua en casa y Pili pregunta si llama al plomero')
    return alfred_says.pop(0) if alfred_says else 'SILENCE'


A._alfred_notify = urgent_turn
reset()
msg('familia@g.us', 'urgente: se cortó el agua y hay una pérdida en la cocina, ¿llamo al plomero?', 300,
    sender='555@lid', sender_name='Pili')
A._wa_scout_pass()
prompt = asked[0][0] if asked else ''
check("the reader is told it may answer, in this chat only", '(0) The user lets you answer' in prompt
      and '(chat familia@g.us)' in prompt and 'do not send it yourself' in prompt, prompt[:600])
check("  and what it must never say", 'Never a code, password' in prompt and 'never agree to pay' in prompt)
check("  with never sharing personal or family information as the first rule",
      'most important rule: never share personal or family information' in prompt)
check("HomeCore hands the reply, word for word, to the assistant for this chat",
      handed == [{'chat_id': 'familia@g.us', 'text': 'Tomi ya lo vio, llama en 5 minutos'}], handed)
check("one reply goes out through the gate", sends and sends[0].get('allowed') is True
      and sends[0].get('urgent') is True, sends)
check("  and only one", len(sends) == 2 and sends[1].get('allowed') is False, sends)
check("the user is told what was sent, and why",
      pushed and 'Tomi ya lo vio' in pushed[0][0] and 'plomero' in pushed[0][0]
      and pushed[0][1].get('tags') == 'speech_balloon', pushed)
check("the window is shut after the turn", gate('familia@g.us').get('allowed') is False)

print("\n  ...and the limits")
reset()
sends.clear()
A._alfred_notify = lambda username, prompt, **kw: (asked.append((prompt, kw))
                                                   or 'REPLIED: dije algo')
msg('familia@g.us', 'urgente otra vez a las 5', 300, sender='555@lid', sender_name='Pili')
A._wa_scout_pass()
check("a 'REPLIED' with nothing sent is an alert, not a claim", pushed and pushed[0][1].get('tags') == 'warning',
      pushed)
reset()
handed.clear()
A.requests.post = lambda url, json=None, **kw: (handed.append(json) or _Ok())   # the bridge never asks
A._alfred_notify = urgent_turn
msg('familia@g.us', 'urgente: ¿alguien tiene la llave?', 300, sender='555@lid', sender_name='Pili')
A._wa_scout_pass()
check("a reply the gate never saw is told as not sent: an alert with the draft",
      handed and pushed and pushed[0][1].get('tags') == 'warning' and 'Tomi ya lo vio' in pushed[0][0], pushed)
check("  and the window is shut again", gate('familia@g.us').get('allowed') is False)
A.requests.post = assistant_post
conn = A._wa_conn()
conn.execute("UPDATE wa_chats SET urgent_day = ?, urgent_count = ? WHERE chat_id = 'familia@g.us'",
             (A.datetime.now(A.TASKS_TZ).strftime('%Y-%m-%d'), A.WA_URGENT_PER_DAY))
conn.commit()
conn.close()
reset()
A._alfred_notify = urgent_turn
msg('familia@g.us', 'urgente: ¿a qué hora es el turno a las 9 o a las 10?', 300, sender='555@lid')
A._wa_scout_pass()
check("past the day's limit the reader is not offered the reply", asked and '(0) The user lets you answer' not in asked[0][0],
      asked[0][0][:300] if asked else '')
reset()
msg('colegio@g.us', 'urgente: mañana no hay clases a las 8', 300, sender='222@lid')
A._wa_scout_pass()
check("a chat not in 'urgent' is never offered it",
      asked and '(0) The user lets you answer' not in asked[0][0] and 'Never write in WhatsApp' in asked[0][0],
      asked[0][0][:300] if asked else '')
reset()
A._alfred_notify = lambda username, prompt, **kw: (asked.append((prompt, kw)) or 'SILENCE')
conn = A._wa_conn()
conn.execute("UPDATE wa_chats SET urgent_count = 0 WHERE chat_id = 'familia@g.us'")
conn.commit()
conn.close()
msg('familia@g.us', 'Alfred, urgente: Tomi no contesta y el auto quedó en panne a las 8', 300,
    sender='555@lid', sender_name='Pili')
msg('colegio@g.us', 'Alfred, urgente: ¿mañana hay clases a las 8?', 300, sender='222@lid')
A._wa_scout_pass()
check("in an 'urgent' chat, somebody else saying 'Alfred' is read by the reader (the bridge does not answer them)",
      any('auto quedó en panne' in s for s in screened), screened)
check("  elsewhere it is still the bridge's, as before",
      not any('mañana hay clases' in s for s in screened), screened)
reset()
msg('familia@g.us', 'Alfred, urgente: avisale a Pili que voy tarde', 400, sender='me@lid', from_me=1)
msg('familia@g.us', 'urgente: ¿quién busca a los chicos a las 6?', 300, sender='555@lid', sender_name='Pili')
msg('familia@g.us', 'yo los busco a las 6', 250, sender='me@lid', from_me=1)
A._wa_scout_pass()
shown = screened[-1] if screened else ''
check("the owner's own 'Alfred, ...' stays the bridge's, by WhatsApp's word, not a guess",
      'avisale a Pili' not in shown, shown)
check("  and his other messages read as 'You', so Alfred sees he already answered",
      'You: yo los busco' in shown, shown)
print("the notes chat")
plain = A._wa_scout_prompt('Pili', False, 'x', 'hoy')
notes = A._wa_scout_prompt('Yo', False, 'x', 'hoy', '', True)
check("there, a day and a time are a reminder without asking", 'own notes' in notes and 'own notes' not in plain)
check("anywhere, only the very same one is skipped",
      'All four equal' in plain and 'already covers it' not in plain)
chat('notas@lid', 'Yo')
msg('notas@lid', 'dentista viernes 10:30', 300, sender='me@lid', from_me=1)
conn = A._wa_conn()
conn.execute("UPDATE wa_chats SET is_self = 1 WHERE chat_id = 'notas@lid'")
conn.close()
reset()
seen_prompts = []
A._alfred_notify = lambda u, p, **kw: seen_prompts.append(p) or 'SILENCE'
A._wa_scout_pass()
check("the reader knows which chat it is", any('own notes' in p for p in seen_prompts), len(seen_prompts))
A._alfred_notify = real_notify
A.requests.post = real_post

shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("all checks passed" if not failures else f"{len(failures)} FAILED: {failures}"))
raise SystemExit(1 if failures else 0)
