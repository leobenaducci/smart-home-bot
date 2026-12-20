"""Finding a phone in the house: who may, what the phone is told, and the token.

Run: python local/test_find_phone.py   (needs Flask; skips loudly without it)

The rule is locate's -- the phone's owner, or an admin -- and the token the
portal signs is read by home-devices (home_devices/finder.py), so this also
checks that one side's token is the other side's search.
"""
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

tmp = tempfile.mkdtemp(prefix="homecore-findphone-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
SECRET = "p" * 32
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET=SECRET, DEBUG_API_KEY="d" * 32)
os.environ.pop("HOME_DEVICES_LOCAL_URL", None)

ADMIN, MEMBER, OTHER = "999000111", "999000222", "999000333"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s"}, {"username": "%s", "member": "user2"}, {"username": "%s"}]'
            % (ADMIN, MEMBER, OTHER))

sys.path.insert(0, dst)
import app as A  # noqa: E402
sys.path.insert(0, os.path.join(SRC, "..", "..", "home-devices"))
try:
    from home_devices import finder  # noqa: E402
except ImportError:            # inside the portal's image: no home-devices beside it
    finder = None
    print("SKIP: the token cross-check with home-devices needs the whole checkout")

A.ADVANCED_USERS.clear()
A.ADVANCED_USERS.add(ADMIN)
pushed = []
A._geo_push_control = lambda user, tag, extra=None: pushed.append((user, tag, extra))
A._ntfy_topic = lambda user: f"topic-{user}"
A._geo_notify_watched = lambda *a, **k: None

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)[:400]}")
    if not cond:
        failures.append(label)


def client(user):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"] = user
        s["csrf_token"] = "x"
    return c


def post(user, path, body):
    return client(user).post(path, json=body, headers={"X-CSRF-Token": "x"})


try:
    r = post(MEMBER, "/geo/api/find-phone", {"user": OTHER, "wait": False})
    check("a member cannot search someone else's phone", r.status_code == 403, r.get_json())
    check("and nothing is pushed", not pushed, pushed)

    r = post(MEMBER, "/geo/api/find-phone", {"wait": False})
    body = r.get_json()
    check("a member can search their own phone (from another device)", r.status_code == 200, body)
    (user, tag, extra), = pushed
    check("the phone is told to look, with a beacon id", user == MEMBER and tag == "phone_find"
          and extra["uuid"] == A.FIND_BEACON_UUID and 1 <= extra["minor"] <= 65535, extra)
    check("the finder gets the map link", body["url"] == f"/home-devices/?find={extra['token']}#map", body)
    check("and the meter card for the chat", body["card"] == f":::find\nsearch: {extra['token']}\n:::", body)
    check("which a push or a notification never shows raw",
          A._strip_ui_blocks("En la Oficina.\n\n" + body["card"]) == "En la Oficina.", A._strip_ui_blocks(body["card"]))
    check("and is told when the phone has not answered", "note" in body and "room" not in body, body)
    check("including that its app is probably asleep, and opening it helps (2026-12-20)",
          "asleep" in body["note"] and "opening the app" in body["note"], body["note"])
    check("it lasts five minutes", abs(body["until"] - time.time() - A.FIND_PHONE_S) < 5, body)
    if finder:
        search = finder.read_token(SECRET, extra["token"])
        check("home-devices reads the portal's token as this search, with the same beacon",
              search == {"target": MEMBER, "finder": MEMBER, "until": body["until"], "minor": extra["minor"]}
              and (finder.BEACON_UUID, finder.BEACON_MAJOR) == (A.FIND_BEACON_UUID, A.FIND_BEACON_MAJOR), search)

    first_tok = extra["token"]
    pushed.clear()
    again = post(MEMBER, "/geo/api/find-phone", {"wait": False}).get_json()
    check("asking again while it runs is the same search, and the phone is not told twice",
          again["url"].endswith(first_tok + "#map") and not pushed, (again, pushed))

    pushed.clear()
    r = post(ADMIN, "/geo/api/find-phone", {"user": MEMBER, "wait": False})
    check("an admin can search anyone's", r.status_code == 200 and pushed[0][0] == MEMBER, r.get_json())
    tok = pushed[0][2]["token"]

    # The phone never placed itself: Alfred is still told where it was last.
    A._find_first_fix = lambda tok, finder: {"last_seen": {"room": "Oficina", "confidence": "medium",
                                                           "age_s": 4200}}
    A._find_active.clear()
    pushed_before = len(pushed)
    body = post(ADMIN, "/geo/api/find-phone", {"user": OTHER}).get_json()
    check("a phone that has not placed itself still gets its last known room in the answer",
          body.get("last_seen", {}).get("room") == "Oficina" and "Oficina (medium confidence), 70 min ago"
          in body["note"] and "room" not in body, body)

    # Days old is history, not a location: no room is named (2026-12-19).
    A._find_first_fix = lambda tok, finder: {"last_seen": {"room": "Quincho", "confidence": "medium",
                                                           "age_s": 600000}}
    A._find_active.clear()
    body = post(ADMIN, "/geo/api/find-phone", {"user": OTHER}).get_json()
    check("a placement days old is not passed on as where the phone is",
          "last_seen" not in body and "room" not in body and "Quincho" not in body["note"]
          and "Do not name a room" in body["note"] and "asleep" in body["note"], body)

    # A low-confidence placement is still an answer, labelled as one.
    A._find_first_fix = lambda tok, finder: {"room": "Lavadero", "confidence": "low", "age_s": 3}
    A._find_active.clear()
    body = post(ADMIN, "/geo/api/find-phone", {"user": OTHER}).get_json()
    check("a low-confidence room is given, and said to be low confidence",
          body.get("room") == "Lavadero" and body.get("confidence") == "low"
          and "probably in Lavadero" in body.get("note", ""), body)

    # Who: a member id is the person it names, and a name that matches nobody
    # is refused -- it used to search the asker's own phone (2026-12-19).
    A._find_active.clear()
    pushed.clear()
    r = post(ADMIN, "/geo/api/find-phone", {"user": "user2", "wait": False})
    check("a member id finds that member's phone", r.status_code == 200
          and r.get_json()["user"] == MEMBER and pushed[0][0] == MEMBER, (r.get_json(), pushed))
    pushed.clear()
    for path in ("/geo/api/find-phone", "/geo/api/ring", "/geo/api/ring/stop", "/geo/api/locate",
                 "/geo/api/track", "/geo/api/track/stop"):
        r = post(ADMIN, path, {"user": "nobody-here", "wait": False})
        check(f"{path}: an unknown name is refused, not turned into the asker",
              r.status_code == 404 and "nobody-here" in (r.get_json() or {}).get("error", ""), r.get_json())
    check("and no phone is told anything", not pushed, pushed)

    # locate: the phone has not answered within the wait -> the old fix, said to be old.
    A.GEO_LOCATE_WAIT_S = 0.05
    old_ts = int(time.time()) - 600       # fixed: a lambda re-reading the clock looked fresh across a second
    A._get_last_location = lambda u: {"lat": -33.4, "lng": -70.6, "acc": 100, "ts": old_ts}
    A._place_for_location = lambda conn, lat, lng: None
    pushed.clear()
    body = post(ADMIN, "/geo/api/locate", {"user": "user2"}).get_json()
    check("locate asks the named member's phone for a fix", pushed and pushed[0][:2] == (MEMBER, "location_request"),
          pushed)
    check("a stale fix comes back marked stale, with its age",
          body.get("found") and body.get("fresh") is False and "10 min old" in body.get("note", ""), body)
    pushed.clear()
    body = post(ADMIN, "/geo/api/locate", {"user": "user2"}).get_json()
    check("asking again within a minute does not wake the phone or notify again", not pushed, pushed)
    A._get_last_location = lambda u: {"lat": -33.4, "lng": -70.6, "acc": 9, "ts": int(time.time())}
    body = post(ADMIN, "/geo/api/locate", {"user": "user2"}).get_json()
    check("and a fix that arrived since the first ask is fresh", body.get("fresh") is True and not pushed,
          (body, pushed))
    A._locate_active.clear()
    A._get_last_location = lambda u: None
    body = post(ADMIN, "/geo/api/locate", {"user": MEMBER}).get_json()
    check("no fix at all says so, never an empty answer", body.get("found") is False and body.get("note"), body)

    pushed.clear()
    r = post(OTHER, "/geo/api/find-phone/stop", {"token": tok})
    check("a stranger cannot stop a search", r.status_code == 403 and not pushed, r.get_json())
    r = post(ADMIN, "/geo/api/find-phone/stop", {"token": tok})
    check("the finder stops it, and the phone is told", r.status_code == 200
          and pushed == [(MEMBER, "phone_find_stop", {"token": tok})], pushed)
    r = post(ADMIN, "/geo/api/find-phone/stop", {"token": tok[:-2] + "00"})
    check("a forged token is no search", r.status_code == 404, r.get_json())
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if failures:
    print(f"{len(failures)} FAILED: " + ", ".join(failures))
    raise SystemExit(1)
print("all checks passed")
