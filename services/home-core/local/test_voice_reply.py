"""The assist overlay waits for Alfred's answer and speaks it.

Run: python local/test_voice_reply.py   (needs Flask; skips loudly without it)

/chat/voice used to answer as soon as the transcript was saved and push the
reply later -- and only when the chat page was not open, so a voice message sent
from the Android assistant with the app in front of you got no answer you could
see or hear. With `reply=voice` it hands back an id; /chat/voice/reply says
"still working" until the answer exists, and /chat/voice/reply/audio has the
voice gateway speak that stored answer (never text the caller sends). An answer
the overlay collected is not pushed; one it never collected still is.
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

tmp = tempfile.mkdtemp(prefix="homeweb-voicereply-")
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
    f.write('[{"username": "%s", "nanobot_id": 1}, {"username": "%s", "nanobot_id": 2}]'
            % (USER1, USER2))

sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


client = A.app.test_client()
H1 = {'X-Proxy-Secret': PROXY_SECRET, 'X-Proxy-User': USER1}
H2 = {'X-Proxy-Secret': PROXY_SECRET, 'X-Proxy-User': USER2}

# Alfred, held until the test lets him answer.
release = threading.Event()
answer = {'text': "**Son** las 9:03, señor. Más en https://example.invalid/x"}


def fake_notify(username, prompt, day=None, **kw):
    release.wait(10)
    return answer['text']


pushes = []
A._alfred_notify = fake_notify
A._user_watching = lambda u: False
A._ntfy_topic = lambda u: 'topic-' + u
A.send_ntfy = lambda topic, msg, **kw: pushes.append((topic, msg))
A.VOICE_REPLY_PICKUP_S = 1

spoken = []


class _Resp:
    status_code = 200
    content = b'RIFF....WAVEfmt '
    headers = {'Content-Type': 'audio/wav'}


def fake_post(url, json=None, headers=None, timeout=None, **kw):
    spoken.append((url, json))
    return _Resp()


A.requests.post = fake_post

print("an app that does not ask gets the old answer, and the push")
r = client.post('/chat/voice', data={'text': 'hola alfred'}, headers=H1)
check("200 with the transcript", r.status_code == 200 and r.get_json()['text'] == 'hola alfred',
      r.get_data(as_text=True))
check("no reply id", 'reply_id' not in r.get_json())
release.set()
time.sleep(0.3)
check("pushed as before", len(pushes) == 1, pushes)
release.clear()
pushes.clear()

print("reply=voice: an id, 'still working', then the answer")
r = client.post('/chat/voice', data={'text': 'qué hora es', 'reply': 'voice'}, headers=H1)
rid = r.get_json().get('reply_id')
check("an id comes back", bool(rid), r.get_json())
r = client.get(f'/chat/voice/reply?id={rid}', headers=H1)
check("202 while Alfred works", r.status_code == 202 and r.get_json().get('pending') is True,
      r.status_code)
check("another person cannot read it", client.get(f'/chat/voice/reply?id={rid}', headers=H2)
      .status_code == 404)
check("an unknown id is 404", client.get('/chat/voice/reply?id=nope', headers=H1)
      .status_code == 404)
release.set()
for _ in range(50):
    r = client.get(f'/chat/voice/reply?id={rid}', headers=H1)
    if r.status_code != 202:
        break
    time.sleep(0.05)
j = r.get_json()
check("200 with the text", r.status_code == 200 and 'Son' in j['text'], j)
check("'say' is speakable: no markdown, no link",
      j['say'] == 'Son las 9:03, señor. Más en', j['say'])
time.sleep(1.5)
check("collected, so not pushed", pushes == [], pushes)

print("the audio is the stored answer, spoken by the gateway")
r = client.get(f'/chat/voice/reply/audio?id={rid}', headers=H1)
check("WAV back", r.status_code == 200 and r.mimetype == 'audio/wav', r.status_code)
check("the gateway was asked for exactly the stored words",
      spoken and spoken[-1][0].endswith('/v1/tts')
      and spoken[-1][1] == {'text': 'Son las 9:03, señor. Más en'}, spoken)
check("not for another person", client.get(f'/chat/voice/reply/audio?id={rid}', headers=H2)
      .status_code == 404)
release.clear()

print("an overlay that went away: the answer is pushed")
r = client.post('/chat/voice', data={'text': 'otra cosa', 'reply': 'voice'}, headers=H1)
release.set()
time.sleep(2.0)
check("pushed when nobody collected it", len(pushes) == 1, pushes)
release.clear()
pushes.clear()

print("Alfred had nothing to say")
answer['text'] = None
r = client.post('/chat/voice', data={'text': 'eh', 'reply': 'voice'}, headers=H1)
rid = r.get_json()['reply_id']
release.set()
time.sleep(0.3)
r = client.get(f'/chat/voice/reply?id={rid}', headers=H1)
check("200 with empty text, not a hang", r.status_code == 200 and r.get_json()['text'] == '',
      r.get_data(as_text=True))
check("no audio for nothing", client.get(f'/chat/voice/reply/audio?id={rid}', headers=H1)
      .status_code == 404)

print("\na long voice note is waited for")
import io  # noqa: E402

waited = []


class _Words:
    status_code = 200

    def json(self):
        return {'text': 'hola'}


real_post, A.requests.post = A.requests.post, lambda url, timeout=None, **kw: waited.append(timeout) or _Words()
for size in (30_000, 1_175_957):               # a few seconds, and nine minutes
    r = client.post('/chat/transcribe', headers=H1,
                    data={'file': (io.BytesIO(b'x' * size), 'wa.ogg')}, content_type='multipart/form-data')
    check(f"  {size} bytes become words", r.status_code == 200 and r.get_json().get('text') == 'hola', r.data[:200])
A.requests.post = real_post
check("a short one as before, a long one for longer", waited[0] == 110 and 400 < waited[1] < 500, waited)

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"FAILED: {len(failures)}")
    raise SystemExit(1)
print("all passed")
