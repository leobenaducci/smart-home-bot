"""A restarted camera has one stream thread, not one more each time.

Run: python3 test_stream_threads.py

A restart flips `_running` off and back on two seconds later. A thread asleep
in its reconnect delay across both flips used to wake, see True and carry on
beside the new one: an unreachable camera restarted every 30 s collected 674
threads in a day, every one of them dialling the same dead address. The
generation check is what makes the old one stop; this drives it with a camera
whose address can never open, and counts the threads still trying.
"""
import threading
import time

import camera_manager as cm_mod
from camera_manager import CameraConfig, CameraManager

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + repr(detail)}")
    if not cond:
        failures.append(label)


attempts = []
attempts_lock = threading.Lock()


class _Unreachable(Exception):
    pass


def _never_opens(url, *a, **kw):
    with attempts_lock:
        attempts.append(threading.current_thread().name)
    raise _Unreachable("[Errno 113] No route to host")


cm_mod.av.open = _never_opens
_real_sleep = time.sleep
# The thread's backoff is 5-60 s; a test that waits that long is one nobody runs.
cm_mod.time.sleep = lambda s: _real_sleep(min(s, 0.05))

mgr = CameraManager()
cfg = CameraConfig(camera_id="cam-test", device_ip="192.0.2.10", name="Garaje",
                   username="u", password="p", port=554, stream_path="/live0",
                   fps=15, width=640, height=360, rotation=0, stream_type="rtsp")

print("restarting the way the watchdog does")
mgr.add_camera(cfg)
first = mgr.stream_threads["cam-test"]
for _ in range(5):
    # restart_camera_connection, in the order it does it
    mgr._running["cam-test"] = False
    _real_sleep(0.01)
    with mgr._lock:
        mgr._running["cam-test"] = True
        mgr.start_stream_thread(cfg)
_real_sleep(0.5)

current = mgr.stream_threads["cam-test"]
alive = [t for t in threading.enumerate() if t.is_alive() and t.daemon and t is not threading.main_thread()]
check("only the newest stream thread is still running", alive == [current],
      [t.name for t in alive])
check("the first one stopped", not first.is_alive())

with attempts_lock:
    attempts.clear()
_real_sleep(0.3)
with attempts_lock:
    who = set(attempts)
check("and only the current thread keeps dialling", who <= {current.name}, who)

print("\nstopping the camera")
mgr._running["cam-test"] = False
current.join(timeout=2)
check("the last thread stops too", not current.is_alive())

print()
if failures:
    print(f"{len(failures)} FAILED")
    raise SystemExit(1)
print("all passed")
