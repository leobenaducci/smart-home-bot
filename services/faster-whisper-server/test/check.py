#!/usr/bin/env python3
"""The deploy's proof that speech to text hears: real speech in, words out.

/health only says a model loaded. A model that loads and transcribes every clip
as "" -- Parakeet's int8 export under onnx-asr 0.13 did exactly that -- answers
/health the same, and the house hears nothing. So this posts a recording and
asserts what comes back.

Two recordings, synthesized with Kokoro (Apache-2.0) from invented sentences:

- `speech.m4a`, ~9 s: a short clip, recognised whole. An m4a with its index
  (`moov`) at the end, as a phone recorder writes one: piped into ffmpeg that
  decodes to nothing and still exits 0, which once came back as an empty 200.
  Keep it in that layout and above ~50 KB, or this stops checking that.
- `long.ogg`, ~23 s of Opus, as WhatsApp sends a voice note: past parakeet's
  20 s cut-off, so it takes the voice-activity path the short one never does,
  and its pauses must come back as captions with times that move forward --
  the Studio's subtitles are made from them.

    python3 test/check.py <port> [engine]
"""
import json
import sys
import time
import unicodedata
import urllib.request
import uuid
from pathlib import Path

PORT = sys.argv[1] if len(sys.argv) > 1 else "21010"
ENGINE = sys.argv[2] if len(sys.argv) > 2 else ""
BASE = f"http://127.0.0.1:{PORT}"
# Words from every sentence: a decode that stops early, or a model that drops
# a stretch, misses one of them.
CLIPS = {"speech.m4a": ("audio/mp4", ("basura", "martes", "grados", "cena")),
         "long.ogg": ("audio/ogg", ("basura", "grados", "cena", "cocina"))}
DEADLINE = time.time() + 300        # first boot downloads the model


def norm(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def transcribe(name: str, mime: str) -> dict:
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\nes\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n").encode() + Path(__file__).with_name(name).read_bytes() \
        + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{BASE}/transcribe", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


last = "never answered"
while time.time() < DEADLINE:
    try:
        with urllib.request.urlopen(f"{BASE}/health", timeout=10) as r:
            health = json.load(r)
        if ENGINE and health.get("engine", "whisper") != ENGINE:
            last = f"/health says engine {health.get('engine', 'whisper')!r}, the config says {ENGINE!r}"
            time.sleep(5)
            continue
        for name, (mime, words) in CLIPS.items():
            got = transcribe(name, mime)
            text = got.get("text", "")
            # A model that answers but mishears is not going to improve by
            # waiting, so these exit at once rather than retrying.
            missing = [w for w in words if w not in norm(text)]
            # Whisper may run a small model or int8 on a CPU (`home-stack gpu
            # off`, the Speech card's tiny/base), which mishears a word here and
            # there and has always been allowed to. What it must not do is
            # hear nothing: half the words is the bar. Parakeet has one model
            # and is held to all of them.
            allowed = 0 if ENGINE == "parakeet" else len(words) // 2
            if not text.strip() or len(missing) > allowed:
                sys.exit(f"{name}: speech to text answered but missed {missing}: {text!r}")
            segs = got.get("segments") or []
            starts = [s.get("start", 0) for s in segs]
            if name == "long.ogg" and (len(segs) < 2 or starts != sorted(starts)
                                       or any(s["end"] <= s["start"] for s in segs)):
                sys.exit(f"{name}: no usable timing in {segs!r}")
            # Parakeet recognises a short clip whole and splits it by its
            # token times; three sentences in, three captions out.
            if name == "speech.m4a" and ENGINE == "parakeet" and len(segs) < 3:
                sys.exit(f"{name}: one caption for three sentences: {segs!r}")
            print(f"{name}: {len(segs)} segment(s): {text}")
        sys.exit(0)
    except (OSError, ValueError) as e:
        last = str(e)
        time.sleep(5)
sys.exit(f"speech to text did not answer a real clip in 300 s: {last}")
