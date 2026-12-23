"""Documents in WhatsApp pictures: kept in Paperless, everything else deleted.

Run: python local/test_wa_images.py   (needs Flask; skips loudly without it)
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
    from PIL import Image
except ImportError:
    print("SKIP: Flask or Pillow is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-waimg-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  VISION_LOCAL="1", STUDIO_VISION_URL="http://vision.test/v1/chat/completions",
                  STUDIO_VISION_MODEL="m")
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


says, looked, filed = [], [], []
paperless = {'up': True}
A._studio_vision = lambda prompt, images, max_tokens=0: (looked.append(images), says.pop(0) if says else None)[1]
A._paperless_token = lambda u: 'tok'
_real_paperless_file = A._paperless_file
A._paperless_file = lambda u, att, title: paperless['up'] and (filed.append((u, att, title)) or True)


def picture(size=(800, 1000), fmt='JPEG'):
    buf = io.BytesIO()
    Image.new('RGB', size, 'white').save(buf, fmt)
    return buf.getvalue()


def chat(chat_id, name, can_read=1):
    conn = A._wa_conn()
    conn.execute('INSERT OR REPLACE INTO wa_chats (username, chat_id, name, can_read) VALUES (?,?,?,?)',
                 (TOMI, chat_id, name, can_read))
    conn.close()


def offer(wa_id, data, chat_id='mora@lid', name='wa.jpeg'):
    r = client.post('/chat/whatsapp/image', headers={'X-Proxy-Secret': 'p' * 32, 'X-Proxy-User': TOMI},
                    data={'chat_id': chat_id, 'message_id': wa_id, 'file': (io.BytesIO(data), name)})
    return r.get_json()


def state(wa_id):
    conn = A._wa_conn()
    row = conn.execute('SELECT state, title FROM wa_images WHERE wa_id = ?', (wa_id,)).fetchone()
    conn.close()
    return row


def waiting():
    return len(os.listdir(A.WA_IMAGE_DIR)) if os.path.isdir(A.WA_IMAGE_DIR) else 0


chat('mora@lid', 'Mora')
chat('muda@lid', 'Muda', can_read=0)

print("a document is filed, as it came")
PIC = picture((2400, 3000))
check("queued", offer('a', PIC)['queued'] is True)
check("a redelivery is not queued again", offer('a', PIC)['queued'] is False)
says.append('{"document": true, "title": "Boleta de luz, marzo"}')
A._wa_images_pass()
check("filed for the account's owner, original bytes, title and chat",
      len(filed) == 1 and filed[0][0] == TOMI and filed[0][1].data == PIC
      and filed[0][1].content_type == 'image/jpeg' and filed[0][1].filename.endswith('.jpg')
      and filed[0][2] == 'Boleta de luz, marzo — WhatsApp Mora', filed and filed[0][2])
check("the copy is deleted", state('a')[0] == 'filed' and waiting() == 0, state('a'))
check("and not queued again after", offer('a', PIC)['queued'] is False)

print("anything else is deleted")
offer('b', picture())
says.append('{"document": false, "title": "un perro"}')
A._wa_images_pass()
check("not filed, no trace of what it was", len(filed) == 1 and state('b') == ('other', '') and waiting() == 0,
      state('b'))
n = len(looked)
offer('c', picture((120, 120)))
offer('d', b'not a picture')
A._wa_images_pass()
check("a thumbnail and a broken file are never looked at",
      len(looked) == n and state('c')[0] == 'other' and state('d')[0] == 'failed')

print("a muted chat")
check("is not queued", offer('e', picture(), 'muda@lid')['queued'] is False)
offer('f', picture())
chat('mora@lid', 'Mora', can_read=0)
A._wa_images_pass()
check("nor looked at when muted since", len(looked) == n and state('f')[0] == 'other')
chat('mora@lid', 'Mora')

print("what is away is waited for")
offer('g', picture())
for bad in (None, 'sorry', '{"document": "yes"}'):
    if bad:
        says.append(bad)
    A._wa_images_pass()
check("no readable answer: it waits", state('g')[0] == 'pending' and waiting() == 1, state('g'))
paperless['up'] = False
says.append('{"document": true, "title": "Receta"}')
A._wa_images_pass()
n = len(looked)
paperless['up'] = True
A._wa_images_pass()
check("Paperless down: filed later without a second look",
      len(looked) == n and state('g') == ('filed', 'Receta') and filed[-1][2].startswith('Receta'), state('g'))
offer('h', picture((803, 1000)))
conn = A._wa_conn()
conn.execute("UPDATE wa_images SET created = ? WHERE wa_id = 'h'", (int(time.time()) - 8 * 86400,))
conn.close()
A._wa_images_pass()
check("not for ever", state('h')[0] == 'failed' and waiting() == 0, state('h'))

print("the same file again")
n, k = len(looked), len(filed)
offer('a2', PIC, name='otra.jpeg')
A._wa_images_pass()
check("is neither looked at nor filed twice", (len(looked), len(filed)) == (n, k) and state('a2')[0] == 'other')
real_file = _real_paperless_file


class R:
    ok = True

    def __init__(self, count):
        self.count = count

    def json(self):
        return {'count': self.count}


posts, asked = [], []
real_get, real_post, url = A.requests.get, A.requests.post, A.PAPERLESS_URL
A.PAPERLESS_URL = 'http://paperless.test'
A.requests.post = lambda u, **kw: posts.append(u) or R(0)
att = A.mail_intake.Attachment('x.pdf', 'application/pdf', b'abc')
A.requests.get = lambda u, **kw: asked.append(kw['params']) or R(1)
check("one already in Paperless (from an email) counts as taken, and is not sent",
      real_file(TOMI, att, 't') is True and posts == []
      and asked[0]['checksum__iexact'].startswith('ba7816bf'), asked)
A.requests.get = lambda u, **kw: R(0)
check("  another file is sent", real_file(TOMI, att, 't') is True and len(posts) == 1)


def down(u, **kw):
    raise A.requests.ConnectionError()


A.requests.get = down
check("  and so is one Paperless could not be asked about", real_file(TOMI, att, 't') and len(posts) == 2)
A.requests.get, A.requests.post, A.PAPERLESS_URL = real_get, real_post, url

print("a PDF")
PDF = b'%PDF-1.4\n' + b'x' * 500
A.mail_intake.unlock_pdf = lambda data, pw: (data + b'opened', False)
n = len(looked)
offer('p', PDF, name='wa_1797000000000_0a1b2c3d_Contrato 2026.pdf')
A._wa_images_pass()
check("is filed unlocked under its own name, without a look",
      len(looked) == n and state('p')[0] == 'filed' and filed[-1][1].filename == 'Contrato 2026.pdf'
      and filed[-1][1].content_type == 'application/pdf' and filed[-1][1].data == PDF + b'opened'
      and filed[-1][2] == 'Contrato 2026 — WhatsApp Mora', filed[-1][1:])
offer('q', PDF + b'2', name='wa_1797000000000_0a1b2c3d.pdf')
A._wa_images_pass()
check("  or a plain one when it has none", filed[-1][1].filename.startswith('whatsapp_'), filed[-1][1].filename)
check("  and a muted chat's is not taken", offer('r', PDF, 'muda@lid', 'x.pdf')['queued'] is False)

print("some that always fail do not hold up the rest")
real_judge = A._wa_image_judge
sizes = {'bad': (801, 1000), 'good': (802, 1000)}


def judge(data):
    if Image.open(io.BytesIO(data)).size == sizes['bad']:
        raise RuntimeError('boom')
    return True, 'Turno'


A._wa_image_judge = judge
for i in range(3):
    offer(f'bad{i}', picture(sizes['bad']))
offer('good', picture(sizes['good']))
A._wa_images_pass()
A._wa_images_pass()
check("the next one is filed on the following pass", state('good')[0] == 'filed', state('good'))
conn = A._wa_conn()
conn.execute("UPDATE wa_images SET created = 1 WHERE wa_id LIKE 'bad%'")
conn.close()
A._wa_images_pass()
check("and one that crashes is dropped in the end", state('bad0')[0] == 'failed' and waiting() == 0, state('bad0'))
A._wa_image_judge = real_judge

print("no local model")
A.WA_IMAGES = False
check("a PDF needs none", offer('s', PDF, name='x.pdf')['queued'] is True)
check("nothing is taken", offer('i', picture())['queued'] is False and state('i') is None)

shutil.rmtree(tmp, ignore_errors=True)
print("\n%d checks failed" % len(failures) if failures else "\nall checks passed")
raise SystemExit(1 if failures else 0)
