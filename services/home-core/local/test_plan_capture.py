"""The headset floor-plan page: it renders, and its points are stored as sent.

Run: python local/test_plan_capture.py   (needs Flask; skips without it)
"""
import json
import os
import shutil
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__))
try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-plancapture-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)
USER = "999000111"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}]' % USER)
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


A.app.config["TESTING"] = True
anon = A.app.test_client()
c = A.app.test_client()
with c.session_transaction() as s:
    s["user"] = USER
    s["csrf_token"] = "tok"
H = {"X-CSRF-Token": "tok"}
SID = "ab" * 12

print("the page")
r = c.get("/chat/plan-capture")
html = r.get_data(as_text=True)
check("renders for a signed-in person", r.status_code == 200 and "requestSession" in html, r.status_code)
check("asks for local-floor, the space that stays put", "'local-floor'" in html)
check("nobody signed in is sent away", anon.get("/chat/plan-capture").status_code in (302, 401))

print("\npoints")
r = c.post("/chat/plan-capture/points", headers=H, json={"sid": SID, "items": [
    {"kind": "corner", "p": [1.0, 1.2, -3.5], "t": 1, "room": 0, "hand": "right"},
    {"kind": "door", "p": [2, 1, -3], "t": 2, "room": 0, "hand": "left"},
    {"kind": "path", "p": [0, 1.6, 0], "t": 3, "room": 0},
    {"kind": "bogus", "p": [0, 0, 0]},
    {"kind": "corner", "p": [0, "x", 0]},
    {"kind": "corner", "p": [1e9, 0, 0]}]})
check("a batch is accepted, the malformed ones dropped", r.status_code == 200 and r.get_json()["saved"] == 3,
      r.get_json())
path = os.path.join(dst, "backup_data", "plan_capture", USER, SID + ".jsonl")
rows = [json.loads(line) for line in open(path)]
check("stored in order, one line each", [x["kind"] for x in rows] == ["corner", "door", "path"], rows)
check("with what was taken", rows[0] == {"kind": "corner", "p": [1.0, 1.2, -3.5], "t": 1, "room": 0,
                                          "hand": "right"}, rows[0])
c.post("/chat/plan-capture/points", headers=H, json={"sid": SID, "items": [
    {"kind": "corner", "p": [4, 1, -3.5], "t": 4, "room": 1}]})
check("a later batch appends", len(open(path).readlines()) == 4)
check("a capture id that is not one is refused", c.post(
    "/chat/plan-capture/points", headers=H, json={"sid": "../../x", "items": []}).status_code == 400)
r = c.post("/chat/plan-capture/points", headers=H, json={"sid": SID, "items": [
    {"kind": "plane", "p": [0, 1, -4], "t": 5, "room": 0, "pid": 1, "orient": "vertical", "label": "wall",
     "poly": [[0, 0, -4], [3, 0, -4], [3, 2.5, -4], [0, 2.5, -4]]},
    {"kind": "plane", "p": [0, 0, 0], "poly": [[0, "x", 0]]}]})
rows = [json.loads(line) for line in open(path)]
check("a room-setup wall keeps its outline and label", rows[4].get("poly") == [[0.0, 0.0, -4.0], [3.0, 0.0, -4.0],
      [3.0, 2.5, -4.0], [0.0, 2.5, -4.0]] and rows[4].get("label") == "wall" and rows[4].get("pid") == 1, rows[4])
check("a broken outline is dropped, the plane kept", "poly" not in rows[5], rows[5])
c.post("/chat/plan-capture/points", headers=H, json={"sid": SID, "items": [
    {"kind": "orient", "p": [0, 1.6, 0], "t": 6, "room": 0, "face": [0.6, -0.8], "toward": "left",
     "device": "phone", "space": "local"},
    {"kind": "orient", "p": [0, 1.6, 0], "t": 7, "room": 0, "face": [5, 0], "toward": "sideways"}]})
rows = [json.loads(line) for line in open(path)]
check("the facing at Start is kept, with the side of the plan it points to",
      rows[6].get("face") == [0.6, -0.8] and rows[6].get("toward") == "left"
      and rows[6].get("device") == "phone" and rows[6].get("space") == "local", rows[6])
check("a facing that is not a direction, or a side that is not one, is dropped",
      "face" not in rows[7] and "toward" not in rows[7], rows[7])
check("too many points in one batch are refused", c.post(
    "/chat/plan-capture/points", headers=H,
    json={"sid": SID, "items": [{"kind": "path", "p": [0, 0, 0]}] * 501}).status_code == 400)
check("without the CSRF token nothing is stored", c.post(
    "/chat/plan-capture/points", json={"sid": SID, "items": []}).status_code in (400, 403))

print("\nthe filming phone")
r = c.get("/chat/plan-capture/camera")
check("its page renders", r.status_code == 200 and "MediaRecorder" in r.get_data(as_text=True), r.status_code)
_cam_html = r.get_data(as_text=True)
check("every Start is a new recording, so a restart cannot overwrite the last one's pieces",
      "var id = cam = newId();" in _cam_html and "cam: id, seq: seq++" in _cam_html
      and "'&seq=' + p.seq" in _cam_html and "?cam=' + p.cam" in _cam_html)
check("it keeps the app's screen on while filming, and lets it go at Stop",
      "AndroidApp.keepScreenOn(true)" in _cam_html and "AndroidApp.keepScreenOn(false)" in _cam_html)
check("a camera taken away is started again when the page is back",
      "addEventListener('ended', cutOff)" in _cam_html and "resume();" in _cam_html)
check("the headset page says where it is", "chat/plan-capture/camera" in c.get("/chat/plan-capture").get_data(as_text=True))
check("no preview yet: nothing to show", c.get("/chat/plan-capture/frame").status_code == 204)
JPG = b"\xff\xd8" + b"x" * 100
check("something that is not a JPEG is refused", c.post(
    "/chat/plan-capture/frame", headers=H, data=b"nope").status_code == 400)
check("a preview is accepted", c.post(
    "/chat/plan-capture/frame?rec=1&secs=12&pending=3", headers=H, data=JPG).status_code == 200)
r = c.get("/chat/plan-capture/frame")
st = json.loads(r.headers.get("X-Cam-Status") or "{}")
check("the headset gets it, with what the phone is doing",
      r.status_code == 200 and r.data == JPG and st == {"rec": 1, "secs": 12, "pending": 3}, (r.status_code, st))
check("and not again until there is a newer one", c.get(
    "/chat/plan-capture/frame?since=" + r.headers["X-Frame-Time"]).status_code == 204)
live = os.path.join(dst, "backup_data", "plan_capture_video", USER, "live.json")
old = json.load(open(live)); old["t"] -= 60; json.dump(old, open(live, "w"))
check("a preview from a phone that stopped is not shown", c.get("/chat/plan-capture/frame").status_code == 204)
check("another person's preview is not this one's", anon.get("/chat/plan-capture/frame").status_code in (302, 401))
CAM = "cd" * 12
check("the recording's meta is kept", c.post(
    "/chat/plan-capture/video?cam=%s&meta=1" % CAM, headers=H,
    json={"t0": 1700000000000, "mime": "video/mp4", "w": 1920, "h": 1080}).status_code == 200)
for seq in (0, 1, 1):
    c.post("/chat/plan-capture/video?cam=%s&seq=%d" % (CAM, seq), headers=H, data=b"piece%d" % seq)
vd = os.path.join(dst, "backup_data", "plan_capture_video", USER, CAM)
check("pieces are stored one file each, a retry rewriting its own",
      sorted(f for f in os.listdir(vd) if f.endswith(".part")) == ["000000.part", "000001.part"]
      and open(os.path.join(vd, "000001.part"), "rb").read() == b"piece1", os.listdir(vd))
meta = json.load(open(os.path.join(vd, "meta.json")))
check("with when it started", meta.get("t0") == 1700000000000 and meta.get("mime") == "video/mp4", meta)
check("a recording id that is not one is refused", c.post(
    "/chat/plan-capture/video?cam=../x&seq=0", headers=H, data=b"x").status_code == 400)
check("a piece number that is not one is refused", c.post(
    "/chat/plan-capture/video?cam=%s&seq=-1" % CAM, headers=H, data=b"x").status_code == 400)
check("without the CSRF token no piece is stored", c.post(
    "/chat/plan-capture/video?cam=%s&seq=5" % CAM, data=b"x").status_code in (400, 403)
      and not os.path.exists(os.path.join(vd, "000005.part")))

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
