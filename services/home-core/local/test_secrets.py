"""`/secret <name>`: a value passed between your own devices, and kept nowhere.

Run: python local/test_secrets.py   (needs Flask; skips loudly without it)

Pinned here:

- the list carries names, never values -- it is what every page polls and draws;
- the value comes back only to the Copy route, which is a POST behind the CSRF
  check, and is not cached;
- each person sees only their own;
- after 30 minutes it is gone, and discarding takes it at once;
- nothing of it is written anywhere: not the history, not a file;
- the page catches the command before the queue, so it is never Alfred's.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import uuid

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-secrets-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
_repo_i18n = os.path.join(SRC, "..", "..", "..", "i18n")
if not os.path.isdir(os.path.join(dst, "i18n")) and os.path.isdir(_repo_i18n):
    shutil.copytree(_repo_i18n, os.path.join(dst, "i18n"))
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32,
                  DEBUG_API_KEY="d" * 32)

ME, OTHER = "999000111", "999000222"
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 1}, {"username": "%s", "nanobot_id": 2}]'
            % (ME, OTHER))

sys.path.insert(0, dst)
import app as A  # noqa: E402

A.app.config["TESTING"] = True
H = {"X-CSRF-Token": "tok"}

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


def client_for(login):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"] = login
        s["csrf_token"] = "tok"
    return c


me, phone, other = client_for(ME), client_for(ME), client_for(OTHER)
VALUE = "zq" + uuid.uuid4().hex          # built at run time: the tree cannot hold it

r = me.post("/chat/secrets", headers=H, json={"name": "wifi", "value": VALUE})
check("kept", r.status_code == 200, r.get_data(as_text=True))
sid = (r.get_json() or {}).get("id")

listing = phone.get("/chat/secrets")
body = listing.get_data(as_text=True)
check("another device of mine lists it", [s["name"] for s in listing.get_json()["secrets"]] == ["wifi"],
      body)
check("the list never carries the value", VALUE not in body, body)
check("the list is not cached", listing.headers.get("Cache-Control") == "no-store")

got = phone.post(f"/chat/secrets/{sid}/value", headers=H)
check("Copy gets the value", got.get_data(as_text=True) == VALUE, got.status_code)
check("and it is not cached", got.headers.get("Cache-Control") == "no-store")
check("Copy needs the CSRF token", phone.post(f"/chat/secrets/{sid}/value").status_code in (400, 403))
check("Copy is not a GET", phone.get(f"/chat/secrets/{sid}/value").status_code == 405)

check("somebody else does not see it", other.get("/chat/secrets").get_json()["secrets"] == [])
check("nor copy it", other.post(f"/chat/secrets/{sid}/value", headers=H).status_code == 404)

hits = []
for d, _, files in os.walk(tmp):
    for fn in files:
        try:
            with open(os.path.join(d, fn), "rb") as f:
                if VALUE.encode() in f.read():
                    hits.append(fn)
        except OSError:
            pass
check("nothing of it is written to disk", not hits, hits)

r = me.post("/chat/secrets", headers=H, json={"name": "wifi", "value": "second"})
names = [s["name"] for s in me.get("/chat/secrets").get_json()["secrets"]]
check("the same name again replaces it", names == ["wifi"], names)
sid2 = r.get_json()["id"]
check("with the new value", me.post(f"/chat/secrets/{sid2}/value", headers=H).get_data(as_text=True)
      == "second")

real_time = A.time.time
A.time.time = lambda: real_time() + A.SECRET_TTL_S + 1
check("after 30 minutes it is gone from the list", me.get("/chat/secrets").get_json()["secrets"] == [])
check("and from Copy", me.post(f"/chat/secrets/{sid2}/value", headers=H).status_code == 404)
A.time.time = real_time

r = me.post("/chat/secrets", headers=H, json={"name": "alarma", "value": "1234"})
sid3 = r.get_json()["id"]
me.delete(f"/chat/secrets/{sid3}", headers=H)
check("discarding takes it at once", me.get("/chat/secrets").get_json()["secrets"] == [])

check("a name is needed", me.post("/chat/secrets", headers=H, json={"value": "x"}).status_code == 400)
check("a value is needed", me.post("/chat/secrets", headers=H, json={"name": "x"}).status_code == 400)

print("for somebody else")
A._refresh_people(force=True)
_other_folder = A.FILES_FOLDERS.get(OTHER) or OTHER
A.TASKS_NAME_ALIASES[_other_folder] = ["Mora", "morita"]
A.TASKS_NAME_ALIASES[A.FILES_FOLDERS.get(ME) or ME] = ["Tomi"]
for fn in A._PEOPLE_REBUILDERS:
    fn()
pushes = []
A.send_ntfy = lambda topic, msg, **k: pushes.append((topic, msg, k)) or True
A._user_watching = lambda u: False
# A test copy has no catalogue (the deployer stages it), so the push is
# checked by what it is built from: the key and the values handed to it.
A.t_for = lambda login, key, **params: f"{key}|{sorted(params.items())}"

GIFT = "zq" + uuid.uuid4().hex
r = me.post("/chat/secrets", headers=H, json={"name": "alarma", "value": GIFT, "to": "morita"})
check("sent by nickname", r.status_code == 200 and r.get_json().get("to") == "Mora",
      r.get_data(as_text=True))
gid = (r.get_json() or {}).get("id")
theirs = other.get("/chat/secrets").get_json()["secrets"]
check("they list it, with who it is from",
      [(x["name"], x["from"]) for x in theirs] == [("alarma", "Tomi")], theirs)
check("and copy it", other.post(f"/chat/secrets/{gid}/value", headers=H).get_data(as_text=True)
      == GIFT)
check("the sender's devices do not list it",
      all(x["name"] != "alarma" for x in me.get("/chat/secrets").get_json()["secrets"]))
check("nor can the sender copy it back",
      me.post(f"/chat/secrets/{gid}/value", headers=H).status_code == 404)
check("they were told, once", len(pushes) == 1, pushes)
check("the push names the sender and nothing else of it",
      pushes and pushes[0][1] == "chat.secret.push|[('name', 'Tomi')]"
      and GIFT not in str(pushes[0]) and "alarma" not in str(pushes[0]), pushes)
# In the image the catalogue is staged beside the app; in the checkout it is
# three directories up. Either is the same file.
_cat = next(p for p in (os.path.join(SRC, "i18n", "en.json"),
                        os.path.join(SRC, "..", "..", "..", "i18n", "en.json"))
            if os.path.exists(p))
_en = json.load(open(_cat, encoding="utf-8"))
check("and its words carry no placeholder but the sender",
      re.findall(r"\{(\w+)\}", _en["chat.secret.push"]) == ["name"], _en["chat.secret.push"])
r = me.post("/chat/secrets", headers=H, json={"name": "alarma", "value": "x", "to": OTHER})
check("sending the same name again replaces it",
      [x["name"] for x in other.get("/chat/secrets").get_json()["secrets"]] == ["alarma"])
r = other.post("/chat/secrets", headers=H, json={"name": "alarma", "value": "own"})
check("but their own secret of that name is a different one",
      len(other.get("/chat/secrets").get_json()["secrets"]) == 2)
r = me.post("/chat/secrets", headers=H, json={"name": "x", "value": "y", "to": "nadie"})
check("somebody unknown is refused", r.status_code == 400 and "nadie" in r.get_json()["error"],
      r.get_data(as_text=True))
check("sending to yourself is just yours", me.post("/chat/secrets", headers=H, json={
    "name": "self", "value": "v", "to": ME}).get_json().get("to") == "")
_html = me.get("/chat").get_data(as_text=True)
check("the dialog offers the others by name, not you",
      '<option value="%s">Mora</option>' % OTHER in _html
      and '<option value="%s">' % ME not in _html, _html[:0])

page = open(os.path.join(dst, "templates", "chat.html"), encoding="utf-8").read()
send_at = page.index("async function send() {")
check("the page catches /secret before the queue",
      page.index("secretCommand(inputEl.value)", send_at) < page.index("return enqueue();", send_at))
check("the value field is a password field",
      re.search(r'<input id="secret-value" type="password"', page) is not None)

shutil.rmtree(tmp, ignore_errors=True)
if failures:
    print(f"\n{len(failures)} failed: {failures}")
    raise SystemExit(1)
print("\nall checks passed")
