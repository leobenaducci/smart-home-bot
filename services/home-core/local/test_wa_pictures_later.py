"""A WhatsApp picture that came while the card was lent is read when it is back.

Run: python local/test_wa_pictures_later.py   (needs Flask; skips loudly without it)

On 2026-12-25 another program had the vision model's card for most of an hour
and a half: seven pictures were given up on after two minutes each, and their
messages marked as read. What this pins:

- the words of a message are read at once, card or no card;
- its picture is put by, and read once the card is back, exactly once;
- one that fails is tried again later and later, and dropped after two days;
- a muted chat's picture, or a deleted message's, is never looked at;
- nothing is written for the user from a picture read late;
- a household whose vision model has no card of its own is not affected.
"""
import os
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-wapics-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  VISION_LOCAL="1", STUDIO_VISION_URL="http://vision.test/v1/chat/completions",
                  STUDIO_VISION_MODEL="eyes", STUDIO_URL="http://studio.test", STUDIO_SECRET="s" * 32)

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


asked, pushed, warmed, says = [], [], [], []
card = {"lent": True, "warm": True}
real_lent, real_warm = A._vision_lent, A._vision_warm
A._vision_lent = lambda: card["lent"]
A._vision_warm = lambda timeout: warmed.append(timeout) or card["warm"]
A._wa_scout_screen = lambda name, transcript: True
A._alfred_notify = lambda username, prompt, **kw: asked.append((prompt, kw)) or (says.pop(0) if says else 'SILENCE')
A.send_ntfy = lambda topic, message, **kw: pushed.append(message)
A._ntfy_topic = lambda username: 'topic-tomi'
A._user_watching = lambda username: False
A.append_user_history = lambda *a, **kw: None
A._tasks_display_name = lambda username: 'Tomi'
A._wa_draft_hold = lambda *a, **kw: None
NOW = int(time.time())
_ids = iter(range(1, 10_000))


def sql(q, *args):
    conn = A._wa_conn()
    try:
        return conn.execute(q, args).fetchall()
    finally:
        conn.close()


def chat(chat_id, name, mode='off', is_group=0):
    sql('INSERT OR REPLACE INTO wa_chats (username, chat_id, name, is_group, can_read, reply_mode, last_seen) '
        'VALUES (?,?,?,?,1,?,?)', TOMI, chat_id, name, is_group, mode, NOW)


def msg(chat_id, body, age_s=900):
    sql('INSERT INTO wa_log (username, chat_id, sender, sender_name, body, wa_id, ts, from_me) '
        "VALUES (?,?,'111@lid','Mora',?,?,?,0)", TOMI, chat_id, body, f'w{next(_ids)}', NOW - age_s)


def waiting():
    return sql('SELECT chat_id, tries FROM wa_unseen ORDER BY msg_id')


def reset(**state):
    for x in (asked, pushed, warmed, says):
        x.clear()
    card.update(state)


PIC = '[image: /media/wa_1_aa.jpeg]'
chat('school@g.us', 'School', is_group=1)
chat('mora@lid', 'Mora')

print("\nthe card is lent")
msg('school@g.us', f'Trip on Thursday at 9\n{PIC}')
A._wa_scout_pass()
check("the words are read at once", len(asked) == 1 and 'Trip on Thursday at 9' in asked[0][0], asked)
check("without the picture's path", asked and '/media/' not in asked[0][0] and A.WA_IMAGE_LATER in asked[0][0], asked)
check("the picture is put by", waiting() == [('school@g.us', 0)], waiting())
check("the model was not asked to wait for the card", warmed == [], warmed)

reset()
msg('mora@lid', f'[Image]\n{PIC}')
A._wa_scout_pass()
check("only a picture: nothing to read yet, and it is put by", asked == [] and len(waiting()) == 2, (asked, waiting()))
A._wa_scout_pass()
check("and the message is not read again", asked == [] and len(waiting()) == 2, (asked, waiting()))

print("\nstill lent when its turn comes")
reset(warm=False)
A._wa_unseen_pass()
check("it waits in line for the card, longer than the gate does", warmed == [A.WA_UNSEEN_WAIT_S] and
      A.WA_UNSEEN_WAIT_S > 600, warmed)
check("nobody is asked, nothing is lost and no try is counted", asked == [] and
      waiting() == [('school@g.us', 0), ('mora@lid', 0)], waiting())

print("\nthe card is back")
reset(lent=False, warm=True)
says += ['SEEN: a school note about a trip\nCREATED: trip, Thursday 9:00', 'SEEN: a dog\nSILENCE']
A._wa_unseen_pass()
check("each chat's pictures are read in a turn of their own", len(asked) == 2, len(asked))
prompt, kw = asked[0]
check("told to look first and to say what it shows", 'describe_image before anything else' in prompt and 'SEEN: ' in prompt)
check("with the path, and as pictures seen late", '/media/wa_1_aa.jpeg' in prompt and 'could not look' in prompt, prompt[:900])
check("on the Private space's local model", all(k.get('profile') == 'private' for _, k in asked), asked)
check("the person is told what came of it", len(pushed) == 1 and 'Thursday' in pushed[0], pushed)
check("the card is asked for before each", len(warmed) >= 2, warmed)
check("and none is left", waiting() == [], waiting())
reset()
A._wa_unseen_pass()
check("read once", asked == [] and warmed == [], (asked, warmed))

print("\nfree from the start")
msg('mora@lid', f'look\n{PIC}')
A._wa_scout_pass()
check("read at once, picture and all", len(asked) == 1 and '/media/' in asked[0][0] and waiting() == [], waiting())
reset(warm=False)
msg('mora@lid', f'and this\n{PIC}')
A._wa_scout_pass()
check("a vision model that does not come up is the same as a lent card", len(asked) == 1 and
      '/media/' not in asked[0][0] and len(waiting()) == 1, (asked, waiting()))

print("\nlent while he was looking")
sql('DELETE FROM wa_unseen')
reset(lent=False, warm=True)
answer = A._alfred_notify
A._alfred_notify = lambda *a, **kw: card.update(lent=True) or answer(*a, **kw)
msg('mora@lid', f'one more\n{PIC}')
A._wa_scout_pass()
A._alfred_notify = answer
check("its picture is put by", len(waiting()) == 1, waiting())

print("\none that keeps failing")
reset(lent=False, warm=True)
says.append(A.WA_SCOUT_LOCAL_DOWN)
A._wa_unseen_pass()
tries, later = sql('SELECT tries, next_try FROM wa_unseen')[0]
check("is tried again in five minutes, not at once", len(asked) == 1 and tries == 1 and 280 < later - time.time() <= 301, (tries, later))
sql('UPDATE wa_unseen SET next_try = 0, tries = 40')
says.append(A.WA_SCOUT_LOCAL_DOWN)
A._wa_unseen_pass()
check("and never less than once an hour", 3500 < sql('SELECT next_try FROM wa_unseen')[0][0] - time.time() <= 3601)
sql('UPDATE wa_unseen SET next_try = 0, created = ?', NOW - A.WA_SCOUT_MAX_AGE_S - 60)
reset()
A._wa_unseen_pass()
check("after two days it is dropped, unread", asked == [] and waiting() == [], (asked, waiting()))

print("\nanswered for without looking")
reset(lent=True)
msg('mora@lid', f'[Image]\n{PIC}')
A._wa_scout_pass()
reset(lent=False)
for n in range(A.WA_UNSEEN_ASKS):
    says.append('SILENCE')
    sql('UPDATE wa_unseen SET next_try = 0')
    A._wa_unseen_pass()
check("it is asked again, some other time", len(asked) == A.WA_UNSEEN_ASKS and waiting() == [('mora@lid', 3)], waiting())
says.append('ALERT: a leak in the kitchen')
sql('UPDATE wa_unseen SET next_try = 0')
A._wa_unseen_pass()
check("but not for ever: then his answer is taken", waiting() == [] and len(pushed) == 1, (waiting(), pushed))
reset()
msg('mora@lid', f'[Image]\n{PIC}')
card['lent'] = True
A._wa_scout_pass()
reset(lent=False)
says.append('SEEN: a leak ALERT: water in the kitchen')
A._wa_unseen_pass()
check("both on one line is understood", waiting() == [] and pushed and pushed[0].startswith('water'), (waiting(), pushed))

print("\nnot anybody's to look at any more")
for how in ("UPDATE wa_chats SET can_read = 0 WHERE chat_id = 'mora@lid'",
            "DELETE FROM wa_log WHERE chat_id = 'mora@lid'"):
    chat('mora@lid', 'Mora')
    reset(lent=True)
    msg('mora@lid', f'[Image]\n{PIC}')
    A._wa_scout_pass()
    had = len(waiting())
    sql(how)
    reset(lent=False)
    A._wa_unseen_pass()
    check(f"  {how.split()[0].lower()}: never looked at", had == 1 and asked == [] and waiting() == [], (had, asked, waiting()))

print("\nno reply is written from a late one")
chat('mora@lid', 'Mora', mode='urgent')
sql('DELETE FROM wa_scout'), sql('DELETE FROM wa_log')
reset(lent=True)
msg('mora@lid', f'[Image]\n{PIC}')
A._wa_scout_pass()
reset(lent=False)
says.append('SEEN: a door\nSEND: yes, come\nWHY: urgent')
sent = []
A._wa_urgent_send = lambda *a: sent.append(a) or True
A._wa_unseen_pass()
check("not asked for, and not sent", len(asked) == 1 and '"SEND: "' not in asked[0][0] and sent == [] and pushed == [],
      (len(asked), sent, pushed))

print("\nanswering for the user")
chat('mora@lid', 'Mora', mode='cover')
sql('DELETE FROM wa_log')
reset(lent=True)
msg('mora@lid', f'which one do you want?\n{PIC}', 400)
A._wa_cover_pass()
check("a lent card: judged on the words", len(asked) == 1 and 'which one' in asked[0][0] and '/media/' not in asked[0][0], asked)
sql('DELETE FROM wa_log'), sql('DELETE FROM wa_cover')
reset()
msg('mora@lid', f'[Image]\n{PIC}', 400)
A._wa_cover_pass()
check("only a picture waits for the card", asked == [] and sql('SELECT * FROM wa_cover') == [], asked)

print("\na long caption")
rows = [(1, '111@lid', 'word ' * 300 + PIC, NOW, 'Mora', 0, 0)]
check("is cut, and still says where its picture is", PIC in A._wa_scout_transcript(rows, set()) and
      len(A._wa_scout_transcript(rows, set())) < 720)

print("\nwho has the card")
calls = []


def studio(reservations, ok=True):
    def get(url, **kw):
        calls.append(url)
        if reservations is None:
            raise A.requests.ConnectionError('down')
        return SimpleNamespace(ok=ok, json=lambda: {'reservations': reservations})
    A.requests.get = get


for label, reservations, want in (
        ("nobody", [], False), ("another program", [{'state': 'granted', 'holder': 'Render farm'}], True),
        ("the vision gate itself", [{'state': 'granted', 'holder': 'Vision'}], False),
        ("another one only waiting", [{'state': 'waiting', 'holder': 'Render farm'}], False),
        ("a studio that does not answer", None, False)):
    studio(reservations)
    check(f"  {label}: lent = {want}", real_lent() is want)
check("  asked of the Studio", calls and calls[0] == 'http://studio.test/api/gpu', calls)
A.WA_IMAGES = False
warmed.clear()
card.update(lent=True, warm=False)
check("a vision model with no card of its own never waits", A._vision_ready() is True and warmed == [])

gate = os.path.join(SRC, '..', '..', '..', 'deploy', 'host', 'vision-gate.py')
if os.path.exists(gate):
    check("the gate reserves under the name looked for here",
          f'ENV.get("HOLDER", "{A.VISION_HOLDER}")' in open(gate, encoding='utf-8').read())

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all good'}")
raise SystemExit(1 if failures else 0)
