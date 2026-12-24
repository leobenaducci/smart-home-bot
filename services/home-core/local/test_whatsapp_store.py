"""The WhatsApp store: what is kept, who may read it, and what may be answered.

Run: python local/test_whatsapp_store.py   (needs Flask; skips loudly without it)

nanobot's WhatsApp channel is linked to one person's account and POSTs every
message here. This is the other half of the division the phone-notification
relay already uses: the channel is transport, HomeCore is the store AND the
permission gate. nanobot decides nothing about what it may answer — it asks,
here, on every message.

The two flags are deliberately asymmetric and this pins that:

- `can_read` defaults ON, because linking the account is the consent and the
  point is that "¿cuánto era la cuenta que mandó Jana?" has an answer. Muting a
  chat stops it being kept at all.
- `reply_mode` defaults 'off' for every chat, forever, because answering is the
  half that sends something out of the house under the user's own name.

The dedupe matters more here than it looks: Baileys replays on reconnect and
WhatsApp redelivers, so the same message arrives repeatedly and a store that
counted each one would answer "¿qué dijo?" with an echo.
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

tmp = tempfile.mkdtemp(prefix="homecore-wa-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32,
                  DEBUG_API_KEY="d" * 32)

USER1 = "user1"
USER2 = "user2"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2},'
            ' {"username": "%s", "nanobot_id": 3}]' % (USER1, USER2))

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


# Proxy auth, exactly as nanobot calls these — the channel POSTs the ingest and
# the skill GETs the queries, both with X-Proxy-*. Not a session cookie: a POST
# on a browser session is CSRF-checked and correctly 403s, which is a property
# worth keeping rather than working around.
_WHO = {'u': USER1}


def as_user(u):
    _WHO['u'] = u


def _h():
    return {'X-Proxy-Secret': 'p' * 32, 'X-Proxy-User': _WHO['u']}


NOW = int(time.time())


def send(chat_id, text, sender="56999", name="", is_group=False, wa_id=None, ts=None):
    return client.post('/chat/whatsapp/message', headers=_h(), json={
        'chat_id': chat_id, 'text': text, 'sender': sender, 'name': name,
        'is_group': is_group, 'message_id': wa_id or f'wa-{abs(hash((chat_id, text)))}',
        'ts': ts or NOW,
    }).get_json()


def search(q, **kw):
    qs = '&'.join([f'q={q}'] + [f'{k}={v}' for k, v in kw.items()])
    return client.get(f'/chat/whatsapp/search?{qs}', headers=_h()).get_json()

# --- Everything is kept, and the chat learns its own name ----------------------
print("\nwhat arrives is kept")
r = send('56911@s.whatsapp.net', 'Jana 2: 17500 carne', name='Jana 2')
check("a message is stored", r.get('stored') is True and r.get('ok'), r)
check("and reading is on by default — the link is the consent",
      r.get('can_read') is True, r)
check("but answering is off, for every chat, from the start",
      r.get('reply_mode') == 'off', r)

send('56911@s.whatsapp.net', 'Jana 2: 21000 super', name='Jana 2')
send('120363@g.us', 'Ana: reunión el jueves', name='Colegio 5°B', is_group=True)
send('56922@s.whatsapp.net', 'Sam: ya voy saliendo', name='Sam')

chats = client.get('/chat/whatsapp/chats', headers=_h()).get_json()['chats']
check("each chat is learned once", len(chats) == 3, [c['name'] for c in chats])
check("a group is marked as one",
      any(c['is_group'] and c['name'] == 'Colegio 5°B' for c in chats), chats)
check("and the message count is per chat",
      next(c['seen_count'] for c in chats if c['name'] == 'Jana 2') == 2, chats)


# --- Finding it again ----------------------------------------------------------
print("\nfinding it again")
r = search('jana')
check("by the sender's name", len(r['entries']) == 2, r)
check("newest first", r['entries'][0]['text'].endswith('21000 super'), r['entries'][0])
check("by a word in the message", len(search('carne')['entries']) == 1)
check("by the chat's name — the handle a group actually has",
      len(search('colegio')['entries']) == 1, search('colegio'))
check("no match is an empty list, not an error", search('pantufla')['entries'] == [])
check("an empty query is refused",
      client.get('/chat/whatsapp/search?q=', headers=_h()).status_code == 400)

send('56933@s.whatsapp.net', '100% seguro', name='Promos')
check("a bare % is text, not a wildcard", len(search('%25')['entries']) == 1,
      search('%25'))

r = client.get('/chat/whatsapp/recent?chat=Colegio 5°B', headers=_h()).get_json()
check("one conversation can be read on its own",
      len(r['entries']) == 1 and 'reunión' in r['entries'][0]['text'], r)


# --- Muting a chat stops it being kept -----------------------------------------
print("\nand by topic, in stretches of conversation")
send('56977@s.whatsapp.net', 'el plomero viene el jueves', name='Nico')
_p = client.get('/chat/whatsapp/search?q=cuando viene el plomero', headers=_h()).get_json()
check("a question finds the stretch it is about",
      len(_p['passages']) == 1 and 'plomero viene' in _p['passages'][0]['text']
      and _p['passages'][0]['chat'] == 'Nico' and _p['entries'] == [], _p)
_p = client.get('/chat/whatsapp/search?q=plomero&chat=nadie', headers=_h()).get_json()
check("kept to one chat, both lists", _p['passages'] == [] and _p['entries'] == [], _p)
client.post('/chat/whatsapp/chats', headers=_h(), json={'chat_id': '56977@s.whatsapp.net', 'can_read': False})
check("a chat muted later is left out of them",
      client.get('/chat/whatsapp/search?q=plomero', headers=_h()).get_json()['passages'] == [])
_WHO['u'] = USER2
check("and nobody else's", client.get('/chat/whatsapp/search?q=plomero', headers=_h()).get_json()['passages'] == [])
_WHO['u'] = USER1

print("\nmuting a chat")
r = client.post('/chat/whatsapp/chats', headers=_h(),
                json={'chat_id': '120363@g.us', 'can_read': False}).get_json()
check("can_read can be turned off", r.get('can_read') is False, r)
r = send('120363@g.us', 'Ana: y también el viernes', name='Colegio 5°B', is_group=True)
check("and then nothing from it is stored", r.get('stored') is False, r)
check("the older message is still there — muting is not deleting",
      len(search('reunión')['entries']) == 1)
check("an unknown chat cannot be configured",
      client.post('/chat/whatsapp/chats', headers=_h(),
                  json={'chat_id': 'nope', 'can_read': True}).status_code == 404)
check("reply_mode only accepts the three it means",
      client.post('/chat/whatsapp/chats', headers=_h(),
                  json={'chat_id': '56911@s.whatsapp.net',
                        'reply_mode': 'siempre'}).status_code == 400)
r = client.post('/chat/whatsapp/chats', headers=_h(),
                json={'chat_id': '56911@s.whatsapp.net', 'reply_mode': 'ask'}).get_json()
check("and 'ask' is settable per chat", r.get('reply_mode') == 'ask', r)
check("which the ingest answer then reports back to the channel",
      send('56911@s.whatsapp.net', 'otra cosa', name='Jana 2').get('reply_mode') == 'ask')


# --- "ask" has to be able to say yes -------------------------------------------
print("\n'preguntar' means the user can actually say yes")


def outbound(chat_id, text='una respuesta'):
    return client.post('/chat/whatsapp/outbound', headers=_h(),
                       json={'chat_id': chat_id, 'text': text}).get_json()


def approve(chat_id):
    return client.post('/chat/whatsapp/approve', headers=_h(),
                       json={'chat_id': chat_id})


JANA = '56911@s.whatsapp.net'          # left in reply_mode 'ask' above
_pushed, _told, _hist = [], [], []
A._alfred_notify = lambda username, prompt, **kw: _told.append(prompt)
A._ntfy_topic = lambda username: 'topic'
A._user_watching = lambda username: False
A.send_ntfy = lambda topic, message, **kw: _pushed.append((message, kw))
_real_append = A.append_user_history
A.append_user_history = lambda username, entry, *a, **kw: _hist.append(entry)


def until(cond):
    for _ in range(100):
        if cond():
            return True
        time.sleep(0.02)
    return False


def answer(draft, send, who=USER1):
    _WHO['u'] = who
    try:
        return client.post('/chat/whatsapp/draft', headers=_h(), json={'id': draft, 'send': send})
    finally:
        _WHO['u'] = USER1


_sent = []


class _Ok:
    ok, status_code, text = True, 200, ''


def bridge(url, json=None, **kw):
    """The assistant's bridge: asks the gate, then sends."""
    if outbound(json['chat_id'], json['text']).get('allowed'):
        _sent.append((json['chat_id'], json['text']))
    return _Ok()


A._nanobot_for = lambda username: ('http://nanobot/v1', 2)
A.WA_DRAFT_SEND_WAIT_S = 0.3
_real_post = A.requests.post
A.requests.post = bridge

check("with no approval, nothing goes out", outbound(JANA, 'Hola, ya le aviso').get('allowed') is False)
check("the user is shown the held reply, with the draft it is about",
      len(_hist) == 1 and _hist[0].get('wa_draft') and _hist[0]['ev'] == 'ev-notif', _hist)
check("  written by the portal, not by a model turn", _told == [], _told)
check("  and a push says a reply is waiting",
      until(lambda: _pushed) and _pushed[0][0] == 'Hola, ya le aviso'
      and 'Jana' in _pushed[0][1].get('title', ''), _pushed)
check("the same words held again do not ask twice",
      outbound(JANA, 'Hola, ya le aviso').get('allowed') is False and len(_hist) == 1, _hist)
d1 = _hist[0]['wa_draft']
check("another member cannot send it", answer(d1, True, USER2).status_code == 404 and not _sent, _sent)
check("nor drop it", answer(d1, False, USER2).status_code == 404)
r = answer(d1, True).get_json()
check("Send sends those words to that chat", r['state'] == 'sent' and _sent == [(JANA, 'Hola, ya le aviso')],
      (r, _sent))
check("a second tap sends nothing more", answer(d1, True).get_json()['state'] == 'sent' and len(_sent) == 1, _sent)
check("the same words from the message tool afterwards: not sent, not asked again",
      outbound(JANA, 'Hola, ya le aviso').get('allowed') is False and len(_hist) == 1, _hist)

outbound(JANA, 'primera')
outbound(JANA, 'segunda')
d2, d3 = _hist[-2]['wa_draft'], _hist[-1]['wa_draft']
check("a newer reply for the chat replaces the older one",
      answer(d2, True).get_json()['state'] == 'replaced' and len(_sent) == 1, _sent)
check("a send of other words is not let out by a waiting draft",
      outbound(JANA, 'tercera cosa').get('allowed') is False)
d4 = _hist[-1]['wa_draft']
check("Don't send drops it", answer(d4, False).get_json()['state'] == 'dropped')
check("  and it cannot be sent after", answer(d4, True).get_json()['state'] == 'dropped' and len(_sent) == 1, _sent)

_n = len(_hist)
check("  nor is it asked again in the same words", outbound(JANA, 'tercera cosa').get('allowed') is False
      and len(_hist) == _n, _hist)
_day = '2001-01-01'          # and the ts below are of that day or later
_q = {'role': 'bot', 'text': '¿La envío?', 'ts': 978500000000}
_real_append(USER1, {**_q, 'wa_draft': 1}, _day)
_real_append(USER1, {**_q, 'wa_draft': 2, 'ts': 978500001000}, _day)
check("a new draft's question is never dropped as a repeat of the last",
      [m.get('wa_draft') for m in A.load_user_history(USER1, _day)] == [1, 2], A.load_user_history(USER1, _day))

outbound(JANA, 'puente caido')
d5 = _hist[-1]['wa_draft']
A.requests.post = lambda *a, **kw: _Ok()        # handed over, never reaches the gate
check("a send that did not go out says so", answer(d5, True).get_json()['state'] == 'failed')
A.requests.post = bridge
check("  and can be tried again", answer(d5, True).get_json()['state'] == 'sent' and _sent[-1][1] == 'puente caido')

outbound(JANA, 'vieja')
d6 = _hist[-1]['wa_draft']
_c = A._wa_conn()
_c.execute('UPDATE wa_drafts SET created = created - ? WHERE id = ?', (A.WA_DRAFT_TTL_S + 5, d6))
_c.close()
check("an old draft is not sent", answer(d6, True).get_json()['state'] == 'expired' and _sent[-1][1] != 'vieja')
check("a malformed answer is refused", answer('1', True).status_code == 400 and answer(d6, 1).status_code == 400)

print("\na yes typed in whatever conversation is on screen")
outbound(JANA, 'Llego a las 6')
d7 = _hist[-1]['wa_draft']
_now = int(time.time() * 1000)
_real_load = A.load_user_history
A.load_user_history = lambda username, day=None, space=None: ([
    {'role': 'bot', 'text': 'Jana te escribió', 'ts': _now - 3000, 'conv': _now - 3000},
    dict(_hist[-1], ts=_now - 2000),
    {'role': 'user', 'text': 'Yes', 'ts': _now, 'conv': _now - 3000}]
    if day == A._tasks_today().isoformat() else [])
_ctx = A._event_context_block(USER1, 'Yes')
check("the turn is told what is waiting and the exact call that sends it",
      'approve_reply' in _ctx and JANA in _ctx and 'held, not sent' in _ctx, _ctx)
_page = client.get('/chat/history?date=' + A._tasks_today().isoformat(), headers=_h()).get_json()
check("the page is told the draft is waiting", _page[1].get('wa_draft_state') == 'pending', _page)
r = client.post('/chat/whatsapp/approve', headers=_h(), json={'chat_id': JANA}).get_json()
check("approve_reply sends the held words itself", r.get('sent') is True and _sent[-1] == (JANA, 'Llego a las 6'),
      (r, _sent))
_ctx = A._event_context_block(USER1, 'Yes')
check("once sent, the call is no longer offered", 'approve_reply' not in _ctx and 'sent' in _ctx, _ctx)
A.load_user_history = _real_load
_c = A._wa_conn()
_c.execute('DELETE FROM wa_drafts')
_c.close()
_pushed.clear()

_hist.clear()
A.append_user_history = lambda username, entry, *a, **kw: _hist.append(entry)
_pushed.clear()
r = outbound('homeweb:999:2026-12-19:1', 'para Jana')
check("a send to something that is not a WhatsApp chat is refused",
      r.get('allowed') is False, r)
check("  and the user is told it did not go out",
      _hist and ('para Jana' in _hist[-1]['text'] or 'send_wrong_target' in _hist[-1]['text'])
      and _pushed, (_hist, _pushed))

_watch = []
_real_watch = A._wa_approval_watch
A._wa_approval_watch = lambda *a, **kw: _watch.append(a)
r = approve(JANA)
check("the user can approve one reply", r.status_code == 200 and r.get_json()['ok'],
      r.get_json())
for _ in range(100):
    if _watch:
        break
    time.sleep(0.02)
check("  and the approval is watched", len(_watch) == 1 and _watch[0][1] == JANA, _watch)
check("and then it is allowed", outbound(JANA).get('allowed') is True)
check("but only once — the approval is consumed by the send",
      outbound(JANA).get('allowed') is False, outbound(JANA))

print("\nan approval nobody used is reported")
_hist.clear()
_c = A._wa_conn()
_c.execute('UPDATE wa_chats SET approved_until = ? WHERE chat_id = ?', (4102444800, JANA))
_c.commit()
_c.close()
_real_watch(_WHO['u'], JANA, 'Jana', 4102444800, wait=0)
check("still unused after the wait: the user hears it was not sent",
      _hist and ('Jana' in _hist[-1]['text'] or 'approved_not_sent' in _hist[-1]['text']), _hist)
_hist.clear()
_real_watch(_WHO['u'], JANA, 'Jana', 123, wait=0)
check("used (or replaced by a newer yes): nothing is said", _hist == [], _hist)


send('56955@s.whatsapp.net', 'buenas vecino', name='Vecino')
OFF = '56955@s.whatsapp.net'
check("a chat set to 'off' cannot be approved at all",
      approve(OFF).status_code == 409, approve(OFF).get_json())
check("and still sends nothing", outbound(OFF).get('allowed') is False)
check("an unknown chat cannot be approved either",
      approve('nope@s.whatsapp.net').status_code == 404)

client.post('/chat/whatsapp/chats', headers=_h(),
            json={'chat_id': OFF, 'reply_mode': 'auto'})
check("'auto' needs no approval", outbound(OFF).get('allowed') is True)
check("and keeps sending", outbound(OFF).get('allowed') is True)


# --- The owner's own question is always answered --------------------------------
print("\nanswering the owner does not depend on reply_mode")


def outbound_owner(chat_id, text='la respuesta'):
    return client.post('/chat/whatsapp/outbound', headers=_h(),
                       json={'chat_id': chat_id, 'text': text,
                             'owner_asked': True}).get_json()


OFFCHAT = '56911@s.whatsapp.net'
client.post('/chat/whatsapp/chats', headers=_h(),
            json={'chat_id': OFFCHAT, 'reply_mode': 'off'})
check("with reply_mode off, an unsolicited message is refused",
      outbound(OFFCHAT).get('allowed') is False, outbound(OFFCHAT))
check("but the answer to something he asked goes out",
      outbound_owner(OFFCHAT).get('allowed') is True, outbound_owner(OFFCHAT))
check("and it is not an approval being spent",
      outbound_owner(OFFCHAT).get('allowed') is True)
check("the unsolicited case is still refused afterwards",
      outbound(OFFCHAT).get('allowed') is False)


# --- The same message twice ----------------------------------------------------
print("\nBaileys replays; the store does not")
first = send('56944@s.whatsapp.net', 'hola', wa_id='dup-1')
again = send('56944@s.whatsapp.net', 'hola', wa_id='dup-1')
check("the first is stored", first.get('stored') is True)
check("the replay is not", again.get('stored') is False, again)
check("and it appears once", len([e for e in search('hola')['entries'] if e['text'] == 'hola']) == 1)

a = send('56944@s.whatsapp.net', 'sin id', wa_id='')
b = send('56944@s.whatsapp.net', 'sin id tambien', wa_id='')
check("two messages the bridge could not identify do not collide",
      a.get('stored') and b.get('stored'), (a, b))


# --- One person's WhatsApp is not another's ------------------------------------
print("\nwhose account it is")
as_user(USER2)
check("Sam sees none of Alex's chats",
      client.get('/chat/whatsapp/chats', headers=_h()).get_json()['chats'] == [])
check("nor his messages", search('jana')['entries'] == [])
r = client.post('/chat/whatsapp/chats', headers=_h(),
                json={'chat_id': '56911@s.whatsapp.net', 'can_read': False}).get_json()
check("nor can she mute one of them",
      r.get('error') is not None, r)
as_user(USER1)
check("and Alex's is untouched", len([e for e in search('jana')['entries'] if e['from'] != 'Alfred']) == 3, search('jana'))

print("\na Studio picture asked for from a WhatsApp chat goes back there")
_WHO['u'] = USER1
_GROUP = '120363000000000000@g.us'
r = client.post('/chat/whatsapp/studio-reply', headers=_h(), json={'chat_id': _GROUP, 'jobs': ['jb1', '../x']})
check("the skill registers the job and the chat", r.status_code == 200 and r.get_json().get('jobs') == 1,
      r.get_json())
check("  only a WhatsApp chat", client.post('/chat/whatsapp/studio-reply', headers=_h(),
      json={'chat_id': 'homeweb:x', 'jobs': ['jb1']}).status_code == 400)


class _Resp:
    def __init__(self, content=b'', ok=True):
        self.content, self.ok, self.status_code, self.text = content, ok, 200 if ok else 500, ''

    def raise_for_status(self):
        if not self.ok:
            raise A.requests.HTTPError('500')


_handed, _fetched = [], []
_real_get, _real_post = A.requests.get, A.requests.post
A.requests.get = lambda url, **kw: (_fetched.append(url) or _Resp(b'\x89PNG fake'))


def _assistant(url, json=None, **kw):
    if url.endswith('/whatsapp/send'):
        _handed.append(json)
        _handed.append(outbound(json['chat_id'], json['text']))       # the bridge asks the gate
        _handed.append(outbound(json['chat_id'], 'y otra'))           # anything after it
        return _Resp()
    return _real_post(url, json=json, **kw)


A.requests.post = _assistant
A._nanobot_for = lambda u: ('http://nanobot-test/v1', 'user1')
A.STUDIO_URL = 'http://studio-test'
check("the finished job's picture is fetched and handed to the assistant for that chat",
      A._wa_studio_deliver(USER1, 'jb1', 'p1', ['images/a.mp4', 'images/a.png'], 'un gato')
      and _fetched == ['http://studio-test/api/projects/p1/file/images/a.png']
      and _handed[0]['chat_id'] == _GROUP and _handed[0]['media'][0]['name'] == 'a.png'
      and A.base64.b64decode(_handed[0]['media'][0]['data']) == b'\x89PNG fake', (_fetched, _handed[:1]))
check("  and the gate lets that one message through, whatever the chat's mode",
      _handed[1].get('allowed') is True and _handed[1].get('mode') == 'owner', _handed[1])
check("  and only that one", _handed[2].get('allowed') is False, _handed[2])
_handed.clear()
check("a job nobody asked for from WhatsApp sends nothing",
      not A._wa_studio_deliver(USER1, 'jb1', 'p1', ['images/a.png'], '') and _handed == [], _handed)
A.requests.get, A.requests.post = _real_get, _real_post

shutil.rmtree(tmp, ignore_errors=True)
print("\n%d checks failed" % len(failures) if failures else "\nall checks passed")
raise SystemExit(1 if failures else 0)
