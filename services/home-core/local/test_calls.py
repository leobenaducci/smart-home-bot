"""Phone calls: a recording from the phone becomes text beside the WhatsApp chats.

Run: python local/test_calls.py   (needs Flask; skips loudly without it)
"""
import io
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

tmp = tempfile.mkdtemp(prefix="homecore-calls-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)
TOMI = "999000111"
with open("users.json", "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}]' % TOMI)
sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_wa_db()
A.app.config['TESTING'] = True
client = A.app.test_client()
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)



home, heard, up = {'yes': True}, [], {'yes': True}
A._stt_up = lambda: up['yes']
A._at_home = lambda: home['yes']


class Said:
    def __init__(self, text): self.text = text
    def raise_for_status(self): pass
    def json(self): return {'text': self.text}


def stt(fh, *a, **k):
    said = heard.pop(0)
    if isinstance(said, Exception):
        raise said
    return Said(said)


A._whisper_transcribe = stt
with client.session_transaction() as s:
    s['user'], s['csrf_token'] = TOMI, 'tok'


def send(name, sound=b'sound', app='1'):
    return client.post('/chat/calls/recording', headers={'X-Alfred-App': app} if app else {},
                       data={'name': name, 'ts': '1798000000', 'file': (io.BytesIO(sound), 'call.m4a')})


def rows(sql, *a):
    c = A._wa_conn()
    try:
        return c.execute(sql, a).fetchall()
    finally:
        c.close()


files = lambda: os.listdir(A.CALL_DIR) if os.path.isdir(A.CALL_DIR) else []

print('who may hand one over')
home['yes'] = False
check('away: refused', send('x.m4a').status_code == 404)
home['yes'] = True
check('a form on another site: refused', send('x.m4a', app='').status_code == 403)
check('nothing was kept', files() == [] and rows('SELECT * FROM call_recordings') == [])

print('the name of the file')
who, ts = A._call_name('Grabación de llamada Mora_261224_171530.m4a', 5)
check('who and when, in Spanish', who == 'Mora' and
      A.datetime.fromtimestamp(ts, A.TASKS_TZ).strftime('%y%m%d%H%M%S') == '261224171530', (who, ts))
check('in English, and a number', A._call_name('Call recording +54 11 5550-1234_261224_171530.m4a', 5)[0] == '+54 11 5550-1234')
check('decomposed accents', A._call_name(A.unicodedata.normalize('NFD', 'Grabación de llamada Mora_261224_171530.m4a'), 5)[0] == 'Mora')
check('any other name is kept as it is', A._call_name('algo.m4a', 5) == ('algo', 5))

print('written down')
N = 'Grabación de llamada Mora_261224_171530.m4a'
long = ' '.join(f'Frase número {i} de la llamada.' for i in range(400))
heard.append(long)
check('accepted', send(N).get_json() == {'ok': True})
check('offered again: already here', send(N).get_json().get('duplicate') is True and len(files()) == 1)
A._calls_pass()
got = rows("SELECT body, sender, ts FROM wa_log WHERE chat_id = 'call:mora' ORDER BY id")
check('every word, in pieces the reader shows whole', ' '.join(g[0] for g in got) == long and all(len(g[0]) <= 600 for g in got), len(got))
check('nobody is taken for the owner', all(g[1] == '' for g in got))
check('at the time of the call, in order', [g[2] for g in got] == list(range(ts, ts + len(got))))
check('the sound is gone', files() == [])
check('a chat of its own, which may not be answered', rows("SELECT name, reply_mode FROM wa_chats WHERE chat_id = 'call:mora'") == [('📞 Mora', 'off')])


def ask(path, **body):
    return client.post('/chat/calls/' + path, json=body, headers={'X-CSRF-Token': 'tok'})


found = ask('search', q='número 42').get_json()['found']
check('and it is found', any(f['with'] == 'Mora' and 'número 42 ' in f['text'] for f in found), found)
check('with somebody else: not', ask('search', q='número 42', person='pili').get_json()['found'] == [])
one = ask('list').get_json()
check('listed, by how it begins', one['total'] == 1 and one['calls'][0]['when'] == '2026-12-24 17:15'
      and one['calls'][0]['text'].endswith('…') and len(one['calls'][0]['text']) < 310, one)
MORA = f"read/{one['calls'][0]['id']}"
parts = [ask(MORA, part=1).get_json()]
while parts[-1]['part'] < parts[0]['parts']:
    parts.append(ask(MORA, part=parts[-1]['part'] + 1).get_json())
check('read whole, in parts an assistant is shown whole', len(parts) > 1 and ' '.join(p['text'] for p in parts) == long
      and all(len(str(p)) < 9000 for p in parts), [len(p['text']) for p in parts])
check('and no part after the last', ask(MORA, part=99).status_code == 404)
check('the first without asking for it', ask(MORA).get_json() == parts[0])
LATER = 'Llamada Mora_261224_181000.m4a'
heard.append('Al final cambiaron el presupuesto a doscientos.')
send(LATER)
A._calls_pass()
hit = ask('search', q='presupuesto').get_json()['found']
check('what a later call said is found in that call', hit and all('18:10' in h['when'] for h in hit if 'presupuesto' in h['text']), hit)
check('and never mixed with the earlier one', not any('presupuesto' in h['text'] and 'Frase' in h['text'] for h in hit), hit)

print('only the Private chat asks about calls')
ALFRED = {'X-Proxy-User': TOMI, 'X-Proxy-Secret': A._proxy_user_token(TOMI)}
for path in ('search?q=número 42', 'recent', 'recent?chat=call:mora', 'chats'):
    got = client.get('/chat/whatsapp/' + path, headers=ALFRED).get_data(as_text=True)
    check(f'WhatsApp says nothing of them: {path}', 'Frase' not in got and 'call:' not in got, got[:200])
mine = [c for c in client.get('/chat/whatsapp/chats').get_json()['chats'] if c['is_call']]
check('its owner sees who, to choose what is kept, and no words', [c['name'] for c in mine] == ['📞 Mora'] and 'Frase' not in str(mine), mine)
with client.session_transaction() as s:
    s['user'] = '999000222'
check("nobody else's", ask('list').get_json()['calls'] == [] and ask(MORA).status_code == 404)
with client.session_transaction() as s:
    s['user'] = TOMI
check('a very long word does not hang it', ''.join(A._call_pieces('a' * 1500)) == 'a' * 1500)

print('when it goes wrong')
told = []
A._wa_tell_user = lambda u, line, title='': told.append(line)
in_words, A.t_for = A.t_for, lambda u, key, **said: f"{key} {said.get('who')}"   # which message, in any language
NICO = 'Call recording Nico_261224_180000.m4a'


def tried(name):
    return rows('SELECT state, tries FROM call_recordings WHERE name = ?', name)[0]


def again():
    c = A._wa_conn(); c.execute('UPDATE call_recordings SET next_try = 0'); c.close()
    A._calls_pass()


up['yes'] = False
send(NICO)
for _ in range(20):
    again()
check('speech to text off, however long: kept, and not a try', len(files()) == 1 and tried(NICO) == ('pending', 0), tried(NICO))
up['yes'] = True
heard.append(OSError('it broke'))
A._calls_pass()
check('refused once: kept', len(files()) == 1 and tried(NICO) == ('pending', 1), tried(NICO))
A._calls_pass()
check('and left alone for a while', tried(NICO) == ('pending', 1), tried(NICO))
for _ in range(5):
    heard.append(OSError('it broke'))
    again()
check('refused for two days: said, kept, and still tried', tried(NICO)[0] == 'pending' and len(files()) == 1 and told == ['chat.calls.slow Nico'], (tried(NICO), told))
def dies(*a, **k):
    up['yes'] = False
    raise A.requests.ConnectionError('gone')
before, hears = tried(NICO), A._whisper_transcribe
A._whisper_transcribe = dies
again()
A._whisper_transcribe, up['yes'] = hears, True
check('speech to text restarted with it in hand: not a try', tried(NICO) == before, tried(NICO))
for _ in range(30):
    heard.append(OSError('it broke'))
    again()
heard.clear()
check('refused for a month: given up, and said', tried(NICO)[0] == 'failed' and files() == [] and told == ['chat.calls.slow Nico', 'chat.calls.failed Nico'], (tried(NICO), told))
send(NICO)
heard.append('')
A._calls_pass()
check('offered again: taken again', tried(NICO)[0] == 'empty')
LONG = 'Call recording Pili_261224_190000.m4a'
send(LONG, b'x' * 300_000)
heard.append('')
A._calls_pass()
check('no words in a long recording: not believed', tried(LONG) == ('pending', 1) and len(files()) == 1, tried(LONG))
c = A._wa_conn(); c.execute('DELETE FROM call_recordings WHERE name = ?', (LONG,)); c.close()
for f in files():
    os.remove(os.path.join(A.CALL_DIR, f))
check('nobody spoke: no chat, no sound', files() == [] and rows("SELECT 1 FROM wa_chats WHERE chat_id = 'call:nico'") == [])
c = A._wa_conn(); c.execute("UPDATE wa_chats SET can_read = 0 WHERE chat_id = 'call:mora'"); c.close()
heard.append('Un secreto.')
send('Call recording Mora_261225_100000.m4a')
A._calls_pass()
check('a chat Alfred may not read is not written down', rows("SELECT 1 FROM wa_log WHERE body = 'Un secreto.'") == [])

A.t_for = in_words

print('the reader reads all of it')
seen = []
A._wa_scout_screen = lambda name, t: (seen.append(t), True)[1]
A._alfred_notify = lambda u, p, **k: 'SILENCE'


def call(who, text, ago):
    when = A.datetime.fromtimestamp(time.time() - ago, A.TASKS_TZ).strftime('%y%m%d_%H%M%S')
    heard.append(text)
    send(f'Call recording {who}_{when}.m4a')
    A._calls_pass()


def read():
    seen.clear()
    A._wa_scout_pass()
    return '\n'.join(seen)


read()
call('Pili', 'Preguntale a Alfred. El turno es el lunes.', 3600)
check('a call that names Alfred', 'El turno' in read())
call('Pili', 'El turno es el martes.', 3 * 86400)
check('one made three days ago', 'martes' in read())
call('Juana', 'PRINCIPIO. ' + ' '.join(f'Frase numero {i} de una llamada bastante larga.' for i in range(1400)) + ' FINAL.', 7200)
call('Juana', 'OTRA llamada.', 3600)
passes = []
while (part := read()):
    passes.append(part)
check('a very long one, from its beginning to its end', 'PRINCIPIO' in passes[0] and any('FINAL' in p for p in passes), len(passes))
check('a stretch at a time', max(map(len, passes)) < 26000, max(map(len, passes)))
check('and the next call by itself', 'OTRA' in passes[-1] and 'FINAL' not in passes[-1])

print('what cannot wait is sent as urgent')
pushed = []
A.send_ntfy = lambda *a, **k: pushed.append(k.get('priority')) or True
A._ntfy_topic = lambda u: 'topic'
A._user_watching = lambda u: False
A._wa_scout_deliver(TOMI, 'Pili', 'ALERT: Pili needs a doctor now')
A._wa_scout_deliver(TOMI, 'Pili', 'CREATED: dentist on Monday')
A._mail_intake_tell(TOMI, 'x', 'y', 'alert', urgent=True)
A._mail_intake_tell(TOMI, 'x', 'phishing', 'alert')
check('an alert is, a reminder or a phishing note is not', pushed == [A.NTFY_HIGH, None, A.NTFY_HIGH, None], pushed)

print('what the reader is told')
p = A._wa_scout_prompt('📞 Mora', False, 'x', 'hoy', is_call=True)
check('that it is a call, and not WhatsApp messages', 'phone call' in p and 'New WhatsApp messages' not in p)
check('a WhatsApp chat reads as before', 'New WhatsApp messages' in A._wa_scout_prompt('Mora', False, 'x', 'hoy'))

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{len(failures)} check(s) failed" if failures else "\nall checks passed")
raise SystemExit(1 if failures else 0)
