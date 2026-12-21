"""A spoken message carries the background cards shown since the person last wrote.

Run: python test_mail_intake_flow.py   (needs Flask; skips loudly without it)

Somebody answered a forwarded email's question right after a voice message, and
the assistant moved the reminder the voice message had set instead: the
spoken turn never saw the email card, and the typed one after it did not
either (2026-12-21).
"""
import json
import os
import shutil
import sys
import tempfile
from email.message import EmailMessage

SRC = os.path.dirname(os.path.abspath(__file__))
try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-voiceev-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
TOMI = '999000111'
with open('users.json', 'w') as f:
    json.dump([{'username': TOMI, 'member': 'user1', 'nanobot_id': 1, 'password': 'x'}], f)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  PAPERLESS_API_TOKEN_USER_1="tok-tomi")
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(name, ok, why=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else "  -- " + why))
    if not ok:
        failures.append(name)

import time  # noqa: E402

sent = []


class Resp:
    status_code = 200
    ok = True

    def json(self):
        return {'choices': [{'message': {'content': 'Listo.'}}]}

    def raise_for_status(self):
        pass


A.requests.post = lambda url, **kw: sent.append(kw['json']['messages'][0]['content']) or Resp()
day = A._tasks_today().isoformat()
now = int(time.time() * 1000)
A.append_user_history(TOMI, {'role': 'bot', 'ev': 'mail-intake', 'ts': now - 60_000,
                             'text': '📧 Jardín: la matrícula vence el martes. ¿Quieres que te lo recuerde?'}, day)

# The voice route saves what was said first, then hands it over.
said = 'Recuérdame pagar la luz en 7 días'
A.append_user_history(TOMI, {'role': 'user', 'text': said, 'conv': now, 'ts': now}, day)
A._voice_deliver(TOMI, said, day)
check('a spoken message carries the email card shown before it',
      sent and 'forwarded email' in sent[-1] and 'matrícula' in sent[-1], str(sent[-1:])[:400])
check('...and what was said is still the turn', sent and said in sent[-1])

# An event-free call (a family message relayed into the conversation) is unchanged.
sent.clear()
A._alfred_notify(TOMI, 'Mensaje de Mora: llego tarde', day)
check('a relayed message is not given the cards', sent and 'forwarded email' not in sent[-1], str(sent)[:300])

# A quick add from the app (typed into the widget): the prompt it sends is
# longer than what it saves to the chat, and it carries the cards too.
sent.clear()
A.append_user_history(TOMI, {'role': 'bot', 'ev': 'wa-scout', 'ts': int(time.time() * 1000),
                             'text': '💬 Grupo: el paseo es mañana. ¿Quieres que te lo recuerde?'}, day)
A.threading.Thread = lambda target, daemon=None, args=(): type('T', (), {'start': lambda self: target(*args)})()
A._announce_parent = lambda u: False
c = A.app.test_client()
with c.session_transaction() as s_:
    s_['user'] = TOMI
r = c.post('/chat/api/quick-add', json={'text': 'sí, mañana a las 9'})
check('a quick add carries the card shown before it',
      r.status_code == 200 and sent and 'WhatsApp reader' in sent[-1] and 'paseo' in sent[-1],
      f'{r.status_code} {str(sent[-1:])[:300]}')

shutil.rmtree(tmp, ignore_errors=True)
print("\nall checks passed" if not failures else f"\n{len(failures)} failed")
sys.exit(1 if failures else 0)
