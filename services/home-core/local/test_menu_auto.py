"""Alfred plans the meals nobody has, and only those.

Run: python local/test_menu_auto.py   (needs Flask; skips loudly without it)

The model proposes; code decides where a dish may go. People are the invented
household: Tomi (a parent) and Juana.
"""
import json
import os
import re
import shutil
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__))
try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-menuauto-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  HOMECORE_MEMBERS="user1,user3", HOMECORE_ADMIN_MEMBERS="user1")
TOMI, JUANA = "999000111", "999000333"
with open("users.json", "w", encoding="utf-8") as f:
    json.dump([{"username": TOMI, "member": "user1", "nanobot_id": 1},
               {"username": JUANA, "member": "user3", "nanobot_id": 3}], f)
sys.path.insert(0, dst)
import app as A  # noqa: E402
from datetime import datetime  # noqa: E402

A.init_menu_db()
A._tasks_is_admin = lambda u: u == TOMI
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)[:400]}")
    if not cond:
        failures.append(label)


def client(login):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf_token"] = login, "x"
    return c


def post(login, path, **body):
    return client(login).post(path, json=body, headers={"X-CSRF-Token": "x"})


def planned():
    conn = A._menu_conn()
    try:
        return {(d, m): (dish, note) for d, m, dish, note in conn.execute(
            "SELECT day, meal, dish, note FROM menu_entries WHERE status = 'planned'")}
    finally:
        conn.close()


asked = []
reply = {"fn": lambda slots: [{"day": d, "meal": m, "dish": f"Plato {d[-2:]} {m}"} for d, m in slots]}


checks = []
verdict = {"fn": lambda dishes: "[]"}


def model(user, chat_id, text, timeout, profile=None, images=None, powerful=False):
    if chat_id.endswith(":ev-menu-check"):
        dishes = re.findall(r"^\d+\. (.+)$", text, re.M)
        checks.append({"text": text, "dishes": dishes, "powerful": powerful})
        return verdict["fn"](dishes)
    slots = A._menu_auto_empty(3, NOW)
    asked.append({"user": user, "text": text, "powerful": powerful, "slots": slots})
    out = reply["fn"](slots)
    return out if isinstance(out, (str, type(None))) else "Claro:\n```json\n" + json.dumps(out) + "\n```"


A._run_nanobot_turn = model
NOW = datetime(2026, 12, 9, 6, 0, tzinfo=A.TASKS_TZ)       # a Wednesday, early
at = lambda d, h: datetime(2026, 12, d, h, 0, tzinfo=A.TASKS_TZ)  # noqa: E731

try:
    print("switching it on")
    check("off until somebody asks", client(TOMI).get("/menu/api/auto").get_json()["days"] == 0
          and A._menu_auto_run(NOW) is None and not asked)
    check("a child cannot", post(JUANA, "/menu/api/auto", days=3).status_code == 403)
    check("nor for a year", post(TOMI, "/menu/api/auto", days=365).status_code == 400)
    check("a parent can", post(TOMI, "/menu/api/auto", days=3).get_json()["days"] == 3)

    print("\nonly what is empty")
    post(TOMI, "/menu/api/set", dish="Porotos granados", day="2026-12-10", meal="lunch")
    n = A._menu_auto_run(NOW)
    got = planned()
    check("today and the next three days, but the meal somebody set", n == 7 and len(got) == 8, (n, got))
    check("  which stays as it was", got[("2026-12-10", "lunch")] == ("Porotos granados", ""), got)
    check("  the rest marked as an idea", got[("2026-12-12", "dinner")][1] != "", got)
    check("asked of the better model, once, with what the family has eaten",
          len(asked) == 1 and asked[0]["powerful"] and "Porotos granados" in asked[0]["text"], asked)
    check("done for the day", A._menu_auto_run(at(9, 9)) is None and len(asked) == 1)
    post(TOMI, "/menu/api/clear", day="2026-12-11", meal="dinner")
    check("a meal cleared stays cleared today", A._menu_auto_run(at(9, 20)) is None
          and ("2026-12-11", "dinner") not in planned())
    NOW = at(10, 6)
    check("the next morning: the new day, and that one", A._menu_auto_run(NOW) == 3
          and ("2026-12-13", "dinner") in planned() and ("2026-12-11", "dinner") in planned(), planned())

    print("\nwhat the model gets wrong")
    NOW = at(11, 13)
    check("lunch is not planned after lunch", all(s != ("2026-12-11", "lunch") for s in A._menu_auto_empty(3, NOW)))
    reply["fn"] = lambda slots: [{"day": "2026-12-10", "meal": "lunch", "dish": "Otra cosa"},
                                 {"day": "2026-12-14", "meal": "breakfast", "dish": "Tostadas"},
                                 {"day": "2026-12-14", "meal": "lunch", "dish": "Budín de zapallo"}]
    check("a slot nobody asked for is ignored", A._menu_auto_run(NOW) == 1
          and planned()[("2026-12-10", "lunch")][0] == "Porotos granados", planned())
    reply["fn"] = lambda slots: None
    before = len(asked)
    runs = [A._menu_auto_run(NOW) for _ in range(6)]
    check("a model that does not answer is asked again, and not all day",
          len(asked) - before == A.MENU_AUTO_TRIES - 1 and runs[-1] is None, (len(asked) - before, runs))
    check("switched off, nothing is planned", post(TOMI, "/menu/api/auto", days=0).get_json()["days"] == 0
          and A._menu_auto_run(at(12, 8)) is None)

    print("\nfood rules")
    add = lambda login, kind, text: post(login, "/menu/api/rules", kind=kind, text=text)  # noqa: E731
    check("a child cannot set them, and can read them", add(JUANA, "never", "brócoli").status_code == 403
          and client(JUANA).get("/menu/api/rules").status_code == 200)
    check("no rules, no second look", not checks)
    reply["fn"] = lambda slots: [{"day": d, "meal": m, "dish": "Tarta de atún" if (d[-2:], m) == ("16", "lunch")
                                  else f"Guiso {d[-2:]} {m}"} for d, m in slots]
    NOW = at(15, 6)
    post(TOMI, "/menu/api/auto", days=3)
    post(TOMI, "/menu/api/set", dish="Empanadas de atún", day="2026-12-17", meal="dinner")
    A._menu_auto_run(NOW)
    check("before the rule, the dish is there", planned()[("2026-12-16", "lunch")][0] == "Tarta de atún")
    got = add(TOMI, "never", "  no   atún ").get_json()
    add(TOMI, "never", "No Atún")
    check("a parent adds one, once", [x["text"] for x in got["rules"]] == ["no atún"] and len(A._menu_rules()) == 1, got)
    check("it is on the menu page and in the list", [x["text"] for x in client(TOMI).get(
        "/menu/api/list").get_json()["rules"]] == ["no atún"])
    tuna = lambda dishes: json.dumps([i for i, d in enumerate(dishes, 1) if "atún" in d])  # noqa: E731
    verdict["fn"] = lambda dishes: None
    A._menu_auto_run(NOW)
    check("when nobody could check, nothing is removed and it is tried again",
          planned()[("2026-12-16", "lunch")][0] == "Tarta de atún" and not A._menu_rules()[0]["checked"])
    verdict["fn"] = tuna
    A._menu_auto_run(NOW)
    check("the dish the assistant planned goes", ("2026-12-16", "lunch") not in planned(), planned())
    check("  the one a person set stays", planned()[("2026-12-17", "dinner")][0] == "Empanadas de atún")
    check("  and proposing it again does not bring it back, though its words are in the question",
          "NEVER: no atún" in asked[-1]["text"] and any("Tarta de atún" in c["dishes"] for c in checks), asked[-1]["text"])
    reply["fn"] = lambda slots: [{"day": d, "meal": m, "dish": "Budín de verduras"} for d, m in slots]
    A._menu_auto_run(NOW)
    check("another one takes its place", planned()[("2026-12-16", "lunch")][0] == "Budín de verduras", planned())
    verdict["fn"] = lambda dishes: "no puedo"
    NOW, before = at(16, 6), len(planned())
    A._menu_auto_run(NOW)
    check("dishes nobody checked against an allergy are not added", len(planned()) == before)
    rid = A._menu_rules()[0]["id"]
    check("a parent takes a rule out", post(TOMI, "/menu/api/rules", remove=rid).get_json()["rules"] == []
          and post(TOMI, "/menu/api/rules", remove=rid).status_code == 404)
    check("and what is not a rule is refused", add(TOMI, "maybe", "x").status_code == 400
          and add(TOMI, "never", "  ").status_code == 400)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if failures:
    print(f"{len(failures)} FAILED: " + ", ".join(failures))
    raise SystemExit(1)
print("all checks passed")
