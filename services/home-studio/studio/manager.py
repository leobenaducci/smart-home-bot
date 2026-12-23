"""The manager: one queue, one card, one worker at a time.

Runs in the API process as a thread. Each round: the next job in the fair
order (store.Store.order), resolved against its project *now* -- a shot that
continues the one before it starts from that shot's chosen take as it is at
this moment, not as it was when the job was queued -- then sent to the
worker, followed, and filed into its project.

The worker is started on demand and stopped after `idle_s` with nothing to
do, which gives the card and the RAM back (worker.py says why that is the
only way). A worker that dies fails the job it was running and is started
fresh for the next one.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from . import analysis, media, recipes, score
from .gpu import Reservations
from .projects import ProjectError, Projects
from .store import Store

log = logging.getLogger("studio.manager")


# Where each WanGP phase sits in one bar from 0 to 1. WanGP's own `progress`
# is per phase and on its own scale (the first real job read "100%" while the
# model was still loading), so the steps decide where the step is known.
PHASE_SPAN = {"loading": (0.0, 0.05), "loading_model": (0.05, 0.15), "encoding_text": (0.15, 0.2),
              "inference": (0.2, 0.95), "denoising": (0.2, 0.95), "decoding": (0.95, 1.0)}


def overall_progress(msg: dict, time_share: float | None = None) -> float:
    """One bar from WanGP's phases. Steps decide where they are known; where
    they are not, `time_share` -- how much of this kind of job's usual time
    has gone -- does, and WanGP's own figure only when neither exists.

    Its own figure is not a measure of anything in a stage with no steps:
    ACE-Step reports 100% as its lyrics-to-music stage *starts*, and a song
    then sat at 95% for five minutes and read as stuck (2026-09-28)."""
    phase = str(msg.get("phase") or "").lower()
    lo, hi = next((span for key, span in PHASE_SPAN.items() if key in phase), (0.2, 0.95))
    steps, step = msg.get("steps") or 0, msg.get("step") or 0
    if steps:
        within = step / steps
    elif time_share is not None:
        # Never quite the end of the stage: a job running long should look
        # slow, not finished.
        within = min(0.9, max(0.0, time_share))
    else:
        raw = float(msg.get("progress") or 0)
        within = raw / 100 if raw > 1 else raw
    return round(lo + (hi - lo) * max(0.0, min(1.0, within)), 3)


class Worker:
    """The child process and its report pipe."""

    def __init__(self, scratch: Path, log_path: Path):
        read_fd, write_fd = os.pipe()
        env = {**os.environ, "STUDIO_SCRATCH": str(scratch)}
        self.log = open(log_path, "ab", buffering=0)
        self.proc = subprocess.Popen([sys.executable, "-m", "studio.worker", str(write_fd)],
                                     stdin=subprocess.PIPE, stdout=self.log, stderr=subprocess.STDOUT,
                                     pass_fds=(write_fd,), env=env, cwd=str(Path(__file__).parent.parent),
                                     text=True, bufsize=1)
        os.close(write_fd)
        self.reports = os.fdopen(read_fd, "r", buffering=1)
        self.model = ""
        self.last_used = time.time()

    def send(self, **msg) -> None:
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def read(self) -> dict | None:
        line = self.reports.readline()
        return json.loads(line) if line else None

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stop(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
        self.log.close()


# More than this in use on the card while the Studio holds nothing there is
# somebody else -- the Programmer's local model takes 10.7 GB of the 12 -- and a
# job started on top of it fails for lack of memory. Measured idle: ~220 MB.
# A card shared with residents that never reserve it (speech recognition, the
# cameras: ~3.1 GB on this house's GPU 0) sets it higher
# (services.home-studio.foreign_mb): what they hold is the card's floor, and
# only memory above it is somebody who should have reserved.
FOREIGN_MB = int(os.environ.get("STUDIO_FOREIGN_MB") or 1500)


def card_used_mb() -> int | None:
    """Memory in use on the card this container sees, in MB; None when it
    cannot be read (no nvidia-smi, no card) -- which is not a reason to stop."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout
        return int(out.split()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


class Manager:
    def __init__(self, store: Store, projects: Projects, scratch: Path, logs: Path,
                 idle_s: float = 600, notify: Callable[[dict], None] | None = None,
                 worker_factory: Callable[[], Worker] | None = None,
                 audio: "analysis.AudioServer | None" = None, characters=None,
                 reservations: Reservations | None = None):
        self.store, self.projects = store, projects
        # Who has the card after the Studio (gpu.py). While anybody holds or
        # waits for it, no job starts here.
        self.gpu = reservations or Reservations()
        self.audio, self.characters = audio, characters
        self.scratch, self.logs = Path(scratch), Path(logs)
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.logs.mkdir(parents=True, exist_ok=True)
        self.idle_s, self.notify = idle_s, notify
        self._factory = worker_factory or (lambda: Worker(self.scratch, self.logs / "worker.log"))
        self.worker: Worker | None = None
        # The latest in-progress picture of the running job, by job id: shown
        # to its owner while the card works, removed when it finishes.
        self.previews: dict[str, Path] = {}
        self.paused = False
        # MB somebody else holds on the card while a job waits for it, else 0.
        self.card_busy = 0
        self.card_used = card_used_mb
        # Why the card is paused, for the page to say: "update" when the
        # deployer holds it to restart the studio, "" when a parent did.
        self.pause_reason = ""
        self._cancelling: set[str] = set()
        # Jobs a pause stopped on the card, to go back to the queue rather
        # than end cancelled.
        self._requeue: set[str] = set()
        # Eye contact runs as a process of its own (studio/eyes.py), not in
        # the generator's: it is killed to cancel or pause, and a crash in
        # LivePortrait takes only it. The command is replaceable for tests.
        self.eyes_cmd = [sys.executable, "-m", "studio.eyes"]
        self._eyes_proc: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="studio-manager", daemon=True)

    # -- control ------------------------------------------------------------
    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self.worker:
            self.worker.stop()

    def wake(self) -> None:
        self._wake.set()

    def cancel(self, job_id: str) -> str | None:
        """Cancel queued or running. The state it was in, or None."""
        job = self.store.get(job_id)
        if not job:
            return None
        if job["state"] == "running" and job["kind"] == "eyes" and self._eyes_proc:
            self._cancelling.add(job_id)
            self.store.update(job_id, phase="cancelling")
            self._eyes_proc.kill()
            return "running"
        if job["state"] == "running" and self.worker and self.worker.alive():
            # Remembered here, not only in the job's phase: the worker keeps
            # reporting progress until WanGP stops, and each report rewrote the
            # phase -- so a cancelled job ended "failed" and its owner was told
            # it could not be made.
            self._cancelling.add(job_id)
            self.worker.send(cancel=job_id)
            self.store.update(job_id, phase="cancelling")
            return "running"
        return self.store.cancel(job_id)

    def pause(self, reason: str = "", now: bool = False) -> str | None:
        """Stop taking jobs. With `now` the one on the card stops too and goes
        back to the queue, to start over on resume: WanGP cannot keep half a
        shot, and a pause that waits out a 25-minute video is not what a person
        pressing it -- or a benchmark that needs the card -- is asking for.
        Only the generator's jobs can be stopped; the audio unit's (listening,
        scores, repaints) take a minute or two and finish. The job stopped, or
        None."""
        self.paused, self.pause_reason = True, reason
        self.wake()
        return self.yield_card() if now else None

    def yield_card(self) -> str | None:
        """Stop the generator's job on the card and put it back in the queue,
        for a pause or a reservation that will not wait for it. The job
        stopped, or None."""
        job = self.store.running()
        if not job or job["kind"] in ("analyze", "repaint", "score"):
            return None
        self._requeue.add(job["id"])
        self.store.update(job["id"], phase="pausing")
        if job["kind"] == "eyes":
            if self._eyes_proc:
                self._eyes_proc.kill()
        elif self.worker and self.worker.alive():
            self._cancelling.add(job["id"])
            self.worker.send(cancel=job["id"])
        return job["id"]

    def status(self) -> dict:
        held = self.gpu.granted()
        return {"worker": bool(self.worker and self.worker.alive()),
                "model": self.worker.model if self.worker else "",
                "paused": self.paused, "pause_reason": self.pause_reason if self.paused else "",
                "card_busy_mb": self.card_busy,
                # Lent: who has the card by reservation, and how many wait.
                "lent": self.gpu.public(held) if held else None,
                "lent_waiting": sum(r["state"] == "waiting" for r in self.gpu.all())}

    # -- the loop -----------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._fail_blocked()
                lent = self.gpu.active()
                job = None if self.paused or lent else self.store.next_job(self.worker.model if self.worker else "")
                if job is None:
                    # Paused or reserved, somebody is waiting for the card --
                    # the Programmer's local model, the coding benchmark, a
                    # program on the LAN (gpu.py) -- so an idle worker goes
                    # now, not after `idle_s`: it held the card for ten minutes
                    # with nothing to do while the Programmer waited
                    # (2026-10-01).
                    if self.worker and (self.paused or lent or time.time() - self.worker.last_used > self.idle_s):
                        log.info("%s: stopping the worker, the card is free",
                                 "paused" if self.paused else "reserved" if lent else f"idle for {int(self.idle_s)}s")
                        self.worker.stop()
                        self.worker = None
                    if lent:
                        self._lend()
                    self._wake.wait(timeout=5)
                    self._wake.clear()
                    continue
                # The card free before a job starts on it. A pause is the polite
                # way to borrow it, and it is lost when the Studio restarts or a
                # person resumes it while the borrower is still there: three
                # songs failed "insufficient VRAM" under the Programmer's model
                # (2026-10-01). Held by somebody else, the job waits its turn.
                used = self.card_used() if self.worker is None else None
                if used is not None and used > FOREIGN_MB:
                    if not self.card_busy:
                        log.info("the card has %s MB in use by something else: %s waits", used, job["id"])
                    self.card_busy = used
                    self._wake.wait(timeout=15)
                    self._wake.clear()
                    continue
                self.card_busy = 0
                self._run(job)
            except Exception:                                  # noqa: BLE001 -- the loop must not die
                log.exception("manager round failed")
                time.sleep(5)

    def _lend(self) -> None:
        """The next reservation gets the card once nothing is on it: this
        worker gone (the loop stops it first) and no more than FOREIGN_MB in
        use -- the Studio's audio unit unloads a few seconds after its last
        job, and a holder who just let go may still be unloading."""
        if self.worker is not None or self.gpu.granted():
            self.card_busy = 0
            return
        used = self.card_used()
        if used is not None and used > FOREIGN_MB:
            self.card_busy = used
            return
        self.card_busy = 0
        r = self.gpu.grant_next()
        if r:
            log.info("the card is lent to %s (%s)", r["holder"], r["purpose"] or "no reason given")

    def _fail_blocked(self) -> None:
        for job in self.store.blocked_forever():
            self.store.update(job["id"], state="failed", finished=time.time(),
                              error="the shot it continues from was not made")

    def _ensure_worker(self) -> Worker:
        if self.worker and not self.worker.alive():
            self.worker = None
        if self.worker is None:
            self.worker = self._factory()
            msg = self.worker.read()
            if not msg or msg.get("kind") != "ready":
                self.worker.stop()
                self.worker = None
                raise RuntimeError("the worker did not start; see worker.log")
        return self.worker

    def _run(self, job: dict) -> None:
        if job["kind"] == "analyze":
            return self._analyze(job)
        if job["kind"] == "repaint":
            return self._repaint(job)
        if job["kind"] == "score":
            return self._score(job)
        if job["kind"] == "eyes":
            return self._eyes(job)
        try:
            params = self._resolve(job)
            settings = recipes.settings_for(job["kind"], params)
        except (recipes.RecipeError, ProjectError, media.MediaError) as exc:
            self.store.update(job["id"], state="failed", finished=time.time(), error=str(exc))
            self._notify(job, ok=False)
            return
        self.store.update(job["id"], state="running", started=time.time(), progress=0, phase="loading")
        try:
            worker = self._ensure_worker()
        except RuntimeError as exc:
            self.store.update(job["id"], state="failed", finished=time.time(), error=str(exc))
            self._notify(job, ok=False)
            return
        if job["id"] in self._requeue:                        # paused while the generator loaded
            self._requeue.discard(job["id"])
            self.store.requeue(job["id"])
            return
        out_dir = self.scratch / job["id"]
        worker.send(run=job["id"], settings=settings, output_dir=str(out_dir))
        worker.model = settings["model_type"]
        result, began, expected = None, time.time(), max(30.0, self.store.seconds_for_job(job))
        while True:
            msg = worker.read()
            if msg is None:
                break                                          # the worker died
            if msg.get("id") != job["id"]:
                continue
            if msg["kind"] == "progress":
                share = (time.time() - began) / expected
                self.store.update(job["id"], progress=overall_progress(msg, share),
                                  **({} if job["id"] in self._cancelling else {"phase": msg.get("phase", "")[:60]}))
            elif msg["kind"] == "preview" and msg.get("file"):
                self.previews[job["id"]] = Path(msg["file"])
            elif msg["kind"] == "done":
                result = msg
                break
        worker.last_used = time.time()
        stale = self.previews.pop(job["id"], None)
        if stale:
            stale.unlink(missing_ok=True)
        paused = job["id"] in self._requeue
        self._requeue.discard(job["id"])
        if paused and not (result and result.get("success")):
            self._cancelling.discard(job["id"])
            if result is None:
                self.worker = None
            self.store.requeue(job["id"])
            log.info("paused: %s goes back to the queue", job["id"])
            return
        if result is None:
            self._cancelling.discard(job["id"])
            self.worker = None
            self.store.update(job["id"], state="failed", finished=time.time(),
                              error="the generator stopped unexpectedly (see worker.log)")
            self._notify(job, ok=False)
            return
        current = self.store.get(job["id"])
        was_cancelled = job["id"] in self._cancelling
        self._cancelling.discard(job["id"])
        if not result["success"]:
            cancelled = was_cancelled or bool(current and current["phase"] == "cancelling")
            self.store.update(job["id"], state="cancelled" if cancelled else "failed", finished=time.time(),
                              error="" if cancelled else "; ".join(result.get("errors") or [])[:1000])
            if not cancelled:
                self._notify(job, ok=False)
            return
        try:
            files = self._file(job, [Path(f) for f in result.get("files") or []])
        except (ProjectError, media.MediaError, OSError) as exc:
            self.store.update(job["id"], state="failed", finished=time.time(), error=f"could not file the result: {exc}")
            self._notify(job, ok=False)
            return
        self.store.update(job["id"], state="done", finished=time.time(), progress=1.0, phase="", files=files)
        self._notify(job, ok=True)

    def _analyze(self, job: dict) -> None:
        """A song listened to (studio/analysis.py), for a music video.

        In the queue like everything else on the card, and the card given back
        before the next job starts: the audio server unloads its model a few
        seconds after using it, and this waits for that. The result is a file
        beside the take and a summary on it; nobody is notified -- the page
        that asked is waiting for it."""
        self.store.update(job["id"], state="running", started=time.time(), progress=0.05, phase="listening")
        work = self.scratch / job["id"]
        try:
            owner, pid = job["owner"], job["project"]
            doc = self.projects.load(owner, pid)
            found = Projects.find(doc, job["target"])
            if not found:
                raise ProjectError("the song is gone")
            item = found[2]
            take = next((t for t in item.get("takes") or [] if t.get("id") == job["params"].get("take")), None)
            if not take:
                raise ProjectError("that version of the song is gone")
            base = self.projects.dir(owner, pid)
            words = item.get("lyrics") if (item.get("kind") or "song") == "song" else item.get("text")
            language = str(item.get("language") or (doc.get("settings") or {}).get("language") or "es")[:5]
            result = analysis.analyze(
                base / take["file"], str(words or ""), language, self.audio, work,
                progress=lambda phase, share: self.store.update(job["id"], progress=share, phase=phase))
            rel = f"takes/{item['id']}/{take['id']}-analysis.json"
            (base / rel).write_text(json.dumps(result, ensure_ascii=False))
            self.projects.set_take_field(owner, pid, item["id"], take["id"], "analysis", {
                "file": rel, "tempo": result["tempo"], "aligned": result["aligned"],
                "sections": len(result["sections"]), "duration": result["duration"],
                "error": result["error"]})
            self.store.update(job["id"], state="done", finished=time.time(), progress=1.0, phase="", files=[rel])
        except Exception as exc:                               # noqa: BLE001 -- reported on the job
            log.exception("analysis %s failed", job["id"])
            self.store.update(job["id"], state="failed", finished=time.time(), error=str(exc)[:500])
        finally:
            shutil.rmtree(work, ignore_errors=True)
            if self.audio and self.audio.url:
                self.audio.wait_idle()

    def _score(self, job: dict) -> None:
        """A song written out as parts to read and practise from.

        Three things on the audio unit and one on the CPU: the song split into
        stems (for playing along without the guitars, or hearing them alone),
        the notes heard in the whole mix, and the score written from them
        (studio/score.py). Filed beside the version it was made from; nobody
        is notified -- the page that asked is waiting for it."""
        self.store.update(job["id"], state="running", started=time.time(), progress=0.05, phase="separating")
        work = self.scratch / job["id"]
        work.mkdir(parents=True, exist_ok=True)
        owner, pid, take_id = job["owner"], job["project"], job["params"].get("take")
        item_id = job["target"]
        try:
            if not (self.audio and self.audio.url):
                raise RuntimeError("the Studio's audio unit is not configured")
            doc = self.projects.load(owner, pid)
            found = Projects.find(doc, item_id)
            if not found:
                raise ProjectError("the song is gone")
            item = found[2]
            take = next((t for t in item.get("takes") or [] if t.get("id") == take_id), None)
            if not take:
                raise ProjectError("that version of the song is gone")
            base = self.projects.dir(owner, pid)
            song = base / take["file"]
            stems = self.audio.separate_stems(song, work)
            self.store.update(job["id"], progress=0.3, phase="transcribing")
            events, midi = self.audio.notes(song, work, list(score.INSTRUMENTS))
            self.store.update(job["id"], progress=0.85, phase="writing")
            hint = float((take.get("analysis") or {}).get("tempo") or 0) or analysis.beats_of(song)[0]
            xml, meta = score.build(events, hint, item.get("title") or doc["name"])
            rel_dir = f"takes/{item_id}/{take['id']}-score"
            out = base / rel_dir
            shutil.rmtree(out, ignore_errors=True)
            out.mkdir(parents=True)
            (out / "score.musicxml").write_text(xml, encoding="utf-8")
            if midi:
                (out / "notes.mid").write_bytes(midi)
            media.mix_audio([stems[k] for k in ("vocals", "drums", "bass") if k in stems], out / "minus.mp3")
            media.mix_audio([stems["other"]], out / "part.mp3")
            self.projects.set_take_field(owner, pid, item_id, take["id"], "score", {
                "state": "done", "dir": rel_dir, "file": f"{rel_dir}/score.musicxml",
                "midi": f"{rel_dir}/notes.mid" if midi else "", "minus": f"{rel_dir}/minus.mp3",
                "part": f"{rel_dir}/part.mp3", **meta})
            self.store.update(job["id"], state="done", finished=time.time(), progress=1.0, phase="",
                              files=[f"{rel_dir}/score.musicxml"])
        except Exception as exc:                               # noqa: BLE001 -- reported on the job and the version
            log.exception("score %s failed", job["id"])
            self.store.update(job["id"], state="failed", finished=time.time(), error=str(exc)[:500])
            try:
                self.projects.set_take_field(owner, pid, item_id, take_id, "score",
                                             {"state": "failed", "error": str(exc)[:300]})
            except ProjectError:
                pass
        finally:
            shutil.rmtree(work, ignore_errors=True)
            if self.audio and self.audio.url:
                self.audio.wait_idle()

    def _eyes(self, job: dict) -> None:
        """A recording's camera with the eyes moved to the lens over the
        stretches its owner marked (studio/eyes.py), filed as a new version
        of the recording: the screen, the microphone and the computer sound
        are the same files, only the camera is new. Its timing is the
        original's, so sections, texts and stretches move to it."""
        owner, pid, item_id = job["owner"], job["project"], job["target"]
        p = job["params"]
        self.store.update(job["id"], state="running", started=time.time(), progress=0.0, phase="loading")
        # The generator holds the card while it waits for work: it goes now,
        # and the next video job starts it again.
        if self.worker:
            self.worker.stop()
            self.worker = None
        work = self.scratch / job["id"]
        work.mkdir(parents=True, exist_ok=True)
        error, result = "", None
        try:
            doc = self.projects.load(owner, pid)
            found = Projects.find(doc, item_id)
            if not found:
                raise ProjectError("the recording is gone")
            item = found[2]
            take = next((t for t in item.get("takes") or [] if t.get("id") == p.get("take")), None)
            if not take or not take.get("cam"):
                raise ProjectError("that version has no camera")
            base = self.projects.dir(owner, pid)
            stamp = job["id"][:8]
            folder = base / "takes" / item_id
            out = folder / f"{stamp}-eyes-cam.mp4"
            spec = work / "job.json"
            spec.write_text(json.dumps({"src": str(base / take["cam"]), "dst": str(work / "cam.mp4"),
                                        "spans": p.get("spans") or [], "strength": p.get("strength", 1.0)}))
            self._eyes_proc = subprocess.Popen([*self.eyes_cmd, str(spec)], stdout=subprocess.PIPE,
                                               stderr=open(self.logs / "eyes.log", "ab"), text=True,
                                               cwd=str(Path(__file__).resolve().parent.parent))
            for line in self._eyes_proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "progress" in msg and job["id"] not in self._cancelling:
                    self.store.update(job["id"], progress=float(msg["progress"]), phase=str(msg.get("phase") or "")[:60])
                elif "error" in msg:
                    error = str(msg["error"])
                elif "done" in msg:
                    result = msg["done"]
            self._eyes_proc.wait()
            if job["id"] in self._requeue:
                self._requeue.discard(job["id"])
                self._cancelling.discard(job["id"])
                self.store.requeue(job["id"])
                log.info("paused: %s goes back to the queue", job["id"])
                return
            if job["id"] in self._cancelling:
                self._cancelling.discard(job["id"])
                self.store.update(job["id"], state="cancelled", finished=time.time())
                self.projects.set_item_field(owner, pid, item_id, "eyes_fix", {"state": "cancelled"})
                return
            if self._eyes_proc.returncode != 0 or result is None:
                raise RuntimeError(error or "eye contact stopped unexpectedly (see eyes.log)")
            folder.mkdir(parents=True, exist_ok=True)
            shutil.move(str(work / "cam.mp4"), out)
            new = {"kind": "eyes", "from": take["id"], "seconds": take.get("seconds"),
                   "cam": str(out.relative_to(base)),
                   "eyes": {"spans": p.get("spans") or [], "strength": p.get("strength", 1.0),
                            "changed": result.get("changed", 0)}}
            for key in ("file", "first", "last", "pc"):
                if take.get(key) and (base / take[key]).is_file():
                    src = base / take[key]
                    dest = folder / f"{stamp}-eyes-{key}{src.suffix}"
                    try:
                        os.link(src, dest)
                    except OSError:
                        shutil.copy2(src, dest)
                    new[key] = str(dest.relative_to(base))
            made = self.projects.add_take(owner, pid, item_id, new)
            current = Projects.find(self.projects.load(owner, pid), item_id)
            for field in ("sections_take", "callouts_take", "eyes_take"):
                if current and current[2].get(field) == take["id"]:
                    self.projects.set_item_field(owner, pid, item_id, field, made["id"])
            self.projects.set_item_field(owner, pid, item_id, "eyes_fix", {"state": "done", "take": made["id"]})
            self.store.update(job["id"], state="done", finished=time.time(), progress=1.0, phase="",
                              files=[new["cam"]])
            self._notify(job, ok=True)
        except Exception as exc:                               # noqa: BLE001 -- reported on the job and the item
            log.exception("eyes %s failed", job["id"])
            self.store.update(job["id"], state="failed", finished=time.time(), error=str(exc)[:500])
            try:
                self.projects.set_item_field(owner, pid, item_id, "eyes_fix",
                                             {"state": "failed", "error": str(exc)[:300]})
            except ProjectError:
                pass
            self._notify(job, ok=False)
        finally:
            self._eyes_proc = None
            shutil.rmtree(work, ignore_errors=True)

    def _repaint(self, job: dict) -> None:
        """Only a stretch of a song made again, on the audio unit's ACE-Step.

        ACE-Step there is ~6 GB, so the video generator is let go first if it
        is resident -- the next video job loads it again, which is the price of
        sharing one card -- and the audio server unloads when it is done."""
        self.store.update(job["id"], state="running", started=time.time(), progress=0.05, phase="loading_model")
        work = self.scratch / job["id"]
        try:
            if not (self.audio and self.audio.url):
                raise RuntimeError("the Studio's audio unit is not configured")
            p = self._resolve(job)
            if self.worker:
                self.worker.stop()
                self.worker = None
            self.store.update(job["id"], progress=0.2, phase="inference")
            made = self.audio.repaint(Path(p["source_file"]), work, start=float(p["start"]), end=float(p["end"]),
                                      lyrics=str(p.get("lyrics") or ""), style=str(p.get("style") or ""),
                                      language=str(p.get("language") or "es"), seed=int(time.time()) % 1_000_000)
            files = self._file(job, [made])
            self.store.update(job["id"], state="done", finished=time.time(), progress=1.0, phase="", files=files)
            self._notify(job, ok=True)
        except Exception as exc:                               # noqa: BLE001 -- reported on the job
            log.exception("repaint %s failed", job["id"])
            self.store.update(job["id"], state="failed", finished=time.time(), error=str(exc)[:500])
            self._notify(job, ok=False)
        finally:
            shutil.rmtree(work, ignore_errors=True)
            if self.audio and self.audio.url:
                self.audio.wait_idle()

    # -- before and after ---------------------------------------------------
    def _refs(self, owner: str, pid: str, p: dict, kind: str = "") -> tuple[list[str], str]:
        """The reference pictures of a picture drawn from them, read now, and
        its prompt with each one's part in it: a character's chosen picture
        (its portrait, or the photo it was given) for each one cast, then the
        style pictures. One deleted since is left out, and the numbering
        follows what is actually sent."""
        files, cast, style, own = [], [], [], []
        for cid in (p.get("ref_chars") or [])[:recipes.MAX_CAST_REFS]:
            try:
                ch = self.characters.get(str(cid), owner, pid) if self.characters else None
            except ProjectError:
                ch = None
            pics = (ch or {}).get("pictures") or []
            i = (ch or {}).get("portrait", -1)
            pic = pics[i] if isinstance(i, int) and 0 <= i < len(pics) else (pics[-1] if pics else "")
            if not pic:
                continue
            try:
                files.append(str(self.characters.file(ch["id"], owner, pid, pic)))
            except ProjectError:
                continue
            cast.append((len(files), ch["name"]))
        for rel in (p.get("ref_shot") or [])[:recipes.MAX_SHOT_REFS]:
            try:
                files.append(str(self.projects.file(owner, pid, str(rel))))
            except ProjectError:
                continue
            own.append(len(files))
        for rel in (p.get("ref_files") or [])[:recipes.MAX_STYLE_REFS]:
            try:
                files.append(str(self.projects.file(owner, pid, str(rel))))
            except ProjectError:
                continue
            style.append(len(files))
        said = []
        if cast:
            said.append("; ".join(f"image {n} is {name}" for n, name in cast)
                        + ": draw each of them as that picture shows them -- face, hair, build, age -- "
                          "even when the picture is a photograph, in the style below. Where a picture has more "
                          "than one person, the character is the main one; nobody else in it is drawn")
        if own and kind == "image":
            said.append(("images " + " and ".join(str(n) for n in own) if len(own) > 1 else f"image {own[0]}")
                        + " are this picture's reference: draw its subject, setting and composition from "
                          "them, as the words above ask")
        elif own:
            said.append(("images " + " and ".join(str(n) for n in own) if len(own) > 1 else f"image {own[0]}")
                        + " are this shot's own reference: draw its setting, objects and composition from "
                          "them, in the film's style")
        if style:
            said.append(("images " + " and ".join(str(n) for n in style) if len(style) > 1 else f"image {style[0]}")
                        + " show the film's style: match their medium, rendering, line, palette and light, "
                          "not their content")
        prompt = str(p.get("prompt") or "")
        if said:
            prompt = f"{prompt}\nReference images: " + ". ".join(said) + "."
        return files, prompt

    def _resolve(self, job: dict) -> dict:
        """The job's params with every reference turned into a file on disk,
        read from the project as it is now."""
        p = dict(job["params"])
        if not job["project"]:
            return p
        owner, pid = job["owner"], job["project"]
        doc = self.projects.load(owner, pid)
        base = self.projects.dir(owner, pid)

        def take_frame(item_id: str, key: str) -> str:
            found = Projects.find(doc, item_id)
            take = Projects.chosen_take(found[2]) if found else None
            if not take or not take.get(key):
                raise ProjectError("the shot it has to match has no take yet")
            return str(base / take[key])

        if p.get("continue_from"):
            p["start_image"] = take_frame(p["continue_from"], "last")
        if p.get("end_at"):
            p["end_image"] = take_frame(p["end_at"], "first")
        if p.get("start_upload"):
            p["start_image"] = str(self.projects.file(owner, pid, p["start_upload"]))
        if p.get("voice_upload"):
            p["voice_file"] = str(self.projects.file(owner, pid, p["voice_upload"]))
        if p.get("voice_char") and self.characters:
            # A character speaking: its own voice sample is what is cloned.
            ch = self.characters.get(p["voice_char"], owner, pid)
            if not ch.get("voice"):
                raise ProjectError("this character has no voice sample yet")
            p["voice_file"] = str(self.characters.file(ch["id"], owner, pid, ch["voice"]))
        if p.get("start_board"):
            # The approved storyboard frame: what the shot starts from.
            p["start_image"] = str(self.projects.file(owner, pid, p["start_board"]))
        if p.get("with_refs"):
            p["image_refs"], p["prompt"] = self._refs(owner, pid, p, job.get("kind", ""))
        if p.get("from_take"):
            # The version a retouch starts from, read when it runs: deleted in
            # the meantime is a clear failure, not a retouch of another one.
            found = Projects.find(doc, job["target"])
            src = next((t for t in (found[2].get("takes") or []) if t.get("id") == p["from_take"]), None) if found else None
            if not src:
                raise ProjectError("the version to retouch is gone")
            p["source_file"] = str(base / src["file"])
        if job["kind"] == "edit":
            found = Projects.find(doc, job["target"])
            take = Projects.chosen_take(found[2]) if found else None
            if not take:
                raise ProjectError("nothing to edit yet")
            p["source_video"] = str(media.for_generator(
                base / take["file"], self.scratch / job["id"] / "source.mp4"))
            p.setdefault("start_image", str(base / take["first"]))
            p.setdefault("end_image", str(base / take["last"]))
        return p

    def _file(self, job: dict, produced: list[Path]) -> list[str]:
        """Move what the card made into the project (or the person's loose
        results) and record the take. Paths returned relative to the project."""
        produced = [f for f in produced if f.is_file()]
        if not produced:
            raise media.MediaError("the generator reported success but wrote nothing")
        if job["kind"] == "portrait" and self.characters:
            # A picture of a character goes to the character, not a project item.
            self.characters.add_picture_file(job["target"], job["owner"], job["project"], produced[0],
                                             admin=bool(job["params"].get("admin")))
            shutil.rmtree(self.scratch / job["id"], ignore_errors=True)
            return []
        owner, pid = job["owner"], job["project"] or "loose"
        if not job["project"]:
            dest_root = self.projects.root / owner / ".loose"
        else:
            dest_root = self.projects.dir(owner, pid)
        take_dir = dest_root / "takes" / (job["target"] or job["id"])
        take_dir.mkdir(parents=True, exist_ok=True)
        rel_files, take = [], {"job": job["id"], "kind": job["kind"], "model": job["model"]}
        # A song's version remembers the words it was sung with: a retouch can
        # change them, and the version kept should not say otherwise.
        if job["kind"] in ("song", "repaint") and job["params"].get("lyrics") is not None:
            take["lyrics"] = str(job["params"]["lyrics"])[:4000]
        if job["params"].get("from_take"):
            take["from"] = job["params"]["from_take"]
        for i, src in enumerate(produced):
            dst = take_dir / f"{job['id']}-{i}{src.suffix.lower()}"
            shutil.move(str(src), dst)
            if dst.suffix == ".mp4":
                try:
                    media.compress_video(dst)
                except (media.MediaError, OSError, subprocess.SubprocessError) as exc:
                    log.warning("could not compress %s: %s", dst.name, exc)
            if dst.suffix in media.LOSSLESS_AUDIO:
                try:
                    dst = media.compress_audio(dst)
                except (media.MediaError, OSError, subprocess.SubprocessError) as exc:
                    # Kept as it came: a big file beats a lost take.
                    log.warning("could not compress %s: %s", dst.name, exc)
            rel = str(dst.relative_to(dest_root))
            rel_files.append(rel)
            if i == 0:
                take["file"] = rel
                if dst.suffix in (".mp4", ".mov", ".webm", ".mkv"):
                    info = media.probe(dst)
                    take["seconds"] = round(info["seconds"], 2)
                    take["first"] = str(media.frame(dst, take_dir / f"{job['id']}-first.png", "first").relative_to(dest_root))
                    take["last"] = str(media.frame(dst, take_dir / f"{job['id']}-last.png", "last").relative_to(dest_root))
                elif dst.suffix in (".wav", ".mp3", ".flac", ".ogg"):
                    take["seconds"] = round(media.probe(dst)["seconds"], 2)
        shutil.rmtree(self.scratch / job["id"], ignore_errors=True)
        if job["params"].get("voice_char") and job["target"] == job["params"]["voice_char"] and self.characters:
            # A voice test lives with the character, one per person who tried it.
            # Only a test: it is queued against the character itself, where a
            # line said in a character's voice -- a narration, a podcast's line
            # -- names the character too but is queued against its own item,
            # and was being filed here as a test, leaving the line unmade.
            self.characters.store_voice_test(job["params"]["voice_char"], owner, pid, dest_root / rel_files[0])
            return []
        elif job["project"] and job["target"]:
            if job["kind"] == "board":
                self.projects.add_board(owner, pid, job["target"], {
                    "file": take["file"], "job": job["id"], "prompt": job["params"].get("shot_prompt", ""),
                    **({"drawn_from": job["params"]["drawn_from"]} if job["params"].get("drawn_from") else {})})
            else:
                # The frame a video started from, so the storyboard can tell
                # a video made before its frame was drawn -- one to make again.
                if job["params"].get("start_board"):
                    take["board"] = job["params"]["start_board"]
                self.projects.add_take(owner, pid, job["target"], take)
        return rel_files

    def _notify(self, job: dict, ok: bool) -> None:
        if self.notify:
            try:
                self.notify({**(self.store.get(job["id"]) or job), "ok": ok})
            except Exception:                                  # noqa: BLE001
                log.exception("notify failed")
