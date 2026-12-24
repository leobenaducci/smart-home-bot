"""Speech to text with NVIDIA Parakeet-TDT-0.6B-v3, behind whisper's API.

Same port, same `/transcribe` and `/health` as ../whisper/server.py, so the
voice gateway, the portal's dictation (and WhatsApp voice notes through it) and
the Studio keep calling one URL whichever engine `services.faster-whisper.engine`
picks. Measured here on 2026-12-19 against large-v3-turbo on the GPU: Spanish
FLEURS 3.39% WER for both, and on eight CPU threads it needs ~0.05 s per second
of audio, about what whisper needs on the card.

What it does not do, and what callers send anyway:

- `language`: Parakeet detects it and cannot be told. It is echoed back so a
  caller reading `language` sees what it asked for. On garbled audio it can
  drift into English where whisper, told `es`, would not.
- `initial_prompt`: ignored; there is no prompt to bias.
"""
import os
import subprocess
import tempfile
import threading
from collections import deque
import time

import numpy as np
import onnx_asr
import onnxruntime as ort
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile

MODEL = os.environ.get("PARAKEET_MODEL", "nemo-parakeet-tdt-0.6b-v3")
# Empty is fp32. See requirements.txt for why that is the default.
QUANTIZATION = os.environ.get("PARAKEET_QUANTIZATION", "") or None
# Half the cores, at most eight: two of these run at once (below), and a host
# with fewer cores than 2 x THREADS is oversubscribed rather than faster.
THREADS = int(os.environ.get("PARAKEET_THREADS") or max(1, min(8, (os.cpu_count() or 2) // 2)))
# Past this a clip goes through voice-activity detection, which is what yields
# timestamps and keeps one long recording from being a single huge input.
# A voice command is a few seconds and is transcribed whole.
WHOLE_UP_TO_S = float(os.environ.get("PARAKEET_WHOLE_UP_TO_S", "20"))
class Turns:
    """One at a time, in the order they asked. A Semaphore wakes whoever is
    quickest, which is the one that just let go."""

    def __init__(self):
        self._cond = threading.Condition()
        self._waiting = deque()

    def __enter__(self):
        me = object()
        with self._cond:
            self._waiting.append(me)
            self._cond.wait_for(lambda: self._waiting[0] is me)

    def __exit__(self, *_):
        with self._cond:
            self._waiting.popleft()
            self._cond.notify_all()


# Two lanes. A long recording (a WhatsApp note, a Studio subtitle piece, a phone
# call) takes the long lane, and only for a stretch of a minute or so at a time:
# an hour's call takes ten minutes here, and a voice note that arrives meanwhile
# is given up on after two. A room's command takes the short lane, which a long
# one never holds -- so a kitchen waiting on a light never queues behind a
# minute of somebody's voice note.
_long = Turns()
_short = threading.Semaphore(int(os.environ.get("PARAKEET_CONCURRENCY", "2")))
RATE = 16000
# Less than this is a tap on the button, not speech: answered empty, as whisper
# did, rather than handed to a model that may refuse a zero-length input.
MIN_SAMPLES = RATE // 10

opts = ort.SessionOptions()
opts.intra_op_num_threads = THREADS
opts.inter_op_num_threads = 1
model = onnx_asr.load_model(MODEL, quantization=QUANTIZATION, sess_options=opts)
# Same weights, with the time of every token: a short clip is still recognised
# whole, but comes back as sentences with real start and end times. The Studio
# turns these into subtitles, and one caption from 0 to the end of the clip --
# what this answered before -- put every sentence on screen at once.
timed_model = model.with_timestamps()
vad_model = model.with_vad(onnx_asr.load_vad("silero", sess_options=opts))
# A silence this long inside a sentence still starts a new caption.
PAUSE_S = 1.0
# A token's time is when it starts; the last one needs a little to be said.
TAIL_S = 0.4


def decode(raw: bytes) -> np.ndarray:
    """Any container ffmpeg reads (wav, webm, ogg/opus, m4a) -> 16 kHz mono float32.

    From a file, not a pipe: an m4a whose index (`moov`) is written at the end
    -- what a phone recorder without "faststart" produces -- needs a seek a
    pipe cannot do, and ffmpeg then writes nothing and still exits 0. That came
    back as empty text with a 200, which reads as "you said nothing".
    """
    with tempfile.NamedTemporaryFile(suffix=".audio") as tmp:
        tmp.write(raw)
        tmp.flush()
        try:
            p = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", tmp.name,
                                "-ac", "1", "-ar", str(RATE), "-f", "f32le", "pipe:1"],
                               capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            raise HTTPException(504, "decoding the audio took longer than 120 s")
    err = p.stderr.decode(errors="replace").strip()
    if p.returncode != 0:
        raise HTTPException(400, f"could not decode audio: {err[:200]}")
    audio = np.frombuffer(p.stdout, dtype=np.float32)
    # Nothing out of something, with ffmpeg complaining: a file it could not
    # read, not silence. Nothing out with no complaint is a clip with no audio
    # in it (a header-only webm from a tap), which is answered empty below.
    if raw and not len(audio) and err:
        raise HTTPException(400, f"could not decode audio: {err[:200]}")
    return audio


def run(audio: np.ndarray) -> list[dict]:
    if len(audio) < MIN_SAMPLES:
        return []
    seconds = len(audio) / RATE
    if seconds <= WHOLE_UP_TO_S:
        return sentences(timed_model.recognize(audio, sample_rate=RATE), seconds)
    out, stretches = [], vad_model.recognize(audio, sample_rate=RATE)
    while True:
        with _long:
            s = next(stretches, None)     # the library works a few sentences ahead
        if s is None:
            return out
        if s.text.strip():
            out.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()})


def sentences(result, seconds: float) -> list[dict]:
    """Token-timed text -> whisper-shaped segments, one per sentence (or pause)."""
    segs, toks, start, prev = [], [], None, None

    def flush():
        text = "".join(toks).strip()
        if text:
            segs.append({"start": round(start, 2),
                         "end": round(min(seconds, prev + TAIL_S), 2), "text": text})
        toks.clear()

    for tok, at in zip(result.tokens or [], result.timestamps or []):
        if toks and tok.startswith(" ") and at - prev > PAUSE_S:
            flush()
        if not toks:
            start = at
        toks.append(tok)
        prev = at
        if tok.strip() in {".", "?", "!", "…"}:
            flush()
    if toks:
        flush()
    # A model that returned text without times (it should not) still answers.
    if not segs and (result.text or "").strip():
        segs = [{"start": 0.0, "end": round(seconds, 2), "text": result.text.strip()}]
    return segs


# Warm up before the port opens, so the deploy's /health poll means "ready".
# This does not prove the model hears: silence comes back empty from a broken
# model too (the int8 failure above). The deploy's verify sends real speech
# (../test/check.py).
_t0 = time.time()
model.recognize(np.zeros(RATE, dtype=np.float32), sample_rate=RATE)
LOAD_S = round(time.time() - _t0, 1)

app = FastAPI()


@app.get("/health")
async def health():
    return {"status": "ok", "model": MODEL, "device": "cpu", "engine": "parakeet",
            "quantization": QUANTIZATION or "fp32", "threads": THREADS}


@app.post("/transcribe")
def transcribe(
    file: UploadFile = File(...),
    initial_prompt: str = Form(default=""),
    language: str = Form(default=""),
):
    # A plain def: FastAPI runs it in its thread pool, so /health stays live.
    audio = decode(file.file.read())
    if len(audio) / RATE > WHOLE_UP_TO_S:
        segments = run(audio)             # takes its turns itself
    else:
        with _short:
            segments = run(audio)
    return {"language": (language or "").split("-")[0].lower(),
            "text": " ".join(s["text"] for s in segments),
            "segments": segments}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
