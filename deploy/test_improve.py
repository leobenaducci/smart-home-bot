"""The self-improvement pipeline's house side: collect, and redact.

Run: ./.venv/bin/python deploy/test_improve.py

Everything here runs on a scratch state tree with invented people -- the
members Tomi and Mora, the login 999000111, the bulb "Oficina Tomi". Nothing
reads /var/lib/home-stack or the live state.

What is pinned is what would leak if it broke: a name the house knows, in any
case or accent, never survives redaction; a shape that identifies somebody
(an address, a phone, a coordinate, a private host) becomes a token; the
guard withholds an episode rather than letting one through. And what would
make the evaluator useless if it broke: a 👎, a Stop, a correction and a
failed turn each become a signal, and a turn billed in two rows is one
episode.
"""
import json
import shutil
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "improve"))
sys.path.insert(0, str(HERE))

import collect as C  # noqa: E402
import redact as R  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


tmp = Path(tempfile.mkdtemp(prefix="improve-"))
state = tmp / "state"
data = state / "home-core" / "data"
data.mkdir(parents=True)
LOGIN = "999000111"
DAY = "2026-09-29"
T0 = 1790690000  # 2026-09-29, mid-morning UTC

# --- the house's own records -------------------------------------------------
cfg = {"members": [{"id": "user1", "display_name": "Tomi", "phone": "+54 9 11 5555 0101",
                    "ntfy_topic": "Tomi", "whatsapp": True, "parents": True},
                   {"id": "user2", "display_name": "Mora Fernández"}],
       "site": {"domain": "casa-ejemplo.net", "host": "hub-ejemplo"},
       "dns": {"portal": "portal.casa-ejemplo.net"}}
(state / "home-core" / "users.json").write_text(json.dumps(
    [{"username": LOGIN, "member": "user1", "hash": "x"}]), encoding="utf-8")
con = sqlite3.connect(data / "family.db")
con.executescript("""
    CREATE TABLE family_profiles (person TEXT, display_name TEXT, full_name TEXT,
        relationship TEXT, birthdate TEXT, timezone TEXT, updated_by TEXT, updated_at TEXT, gender TEXT);
    CREATE TABLE family_relations (id INTEGER, person TEXT, kind TEXT, other TEXT,
        updated_by TEXT, updated_at TEXT);
    INSERT INTO family_profiles (person, display_name, full_name) VALUES
        ('juana', 'Juana', 'Juana Sofía Pérez');
    INSERT INTO family_relations (person, kind, other) VALUES ('juana', 'friend', 'Casa');
""")
con.commit()
con = sqlite3.connect(data / "geo.db")
con.executescript("""
    CREATE TABLE places (id INTEGER, name TEXT, name_key TEXT, lat REAL, lng REAL,
        radius REAL, owner TEXT, created_at TEXT);
    INSERT INTO places (name) VALUES ('Club Náutico Ejemplo'), ('Trabajo');
""")
con.commit()
con = sqlite3.connect(data / "whatsapp.db")
con.executescript("""
    CREATE TABLE wa_chats (username TEXT, chat_id TEXT, name TEXT, is_group INTEGER,
        can_read INTEGER, reply_mode TEXT, seen_count INTEGER, last_seen INTEGER, approved_until INTEGER);
    INSERT INTO wa_chats (name) VALUES ('Nico Ejemplar'), ('Mamá');
""")
con.commit()

# Made up, and assembled here so the source never holds a key-shaped string:
# the publish gate refuses one wherever it is, a fixture included.
FAKE_KEY = "sk-" + "test-0123456789abcdefghij"
(tmp / "config").mkdir()
(tmp / "config" / "smart-home-bot.env").write_text(
    f"OPENCODE_API_KEY={FAKE_KEY}\nEMPTY=\n", encoding="utf-8")
cfg["paths"] = {"config": str(tmp / "config")}
print("\nwhat the house knows about itself")
k = R.harvest(cfg, state)
check("and every credential in the env file", FAKE_KEY in k.exact)
check("members, by display name", {"Tomi", "Mora Fernández"} <= k.people, k.people)
check("and the parts of a full name", {"Juana Sofía Pérez", "Pérez", "Sofía"} <= k.people, k.people)
check("logins and phones as exact values", {LOGIN, "+54 9 11 5555 0101"} <= k.exact, k.exact)
check("places, contacts and hosts", "Club Náutico Ejemplo" in k.places
      and "Nico Ejemplar" in k.contacts and "portal.casa-ejemplo.net" in k.hosts)
check("nor a flag, whose «true» is in every episode as JSON", "True" not in k.all(), k.exact)
check("but not the labels that identify nobody", not ({"Trabajo", "Mamá", "Casa"} & k.all()),
      {"Trabajo", "Mamá", "Casa"} & k.all())

print("\nredaction")
red = R.Redactor(k, b"k" * 32)
raw = ("Tomi dijo que MORA FERNÁNDEZ y juana sofia perez van al Club Nautico Ejemplo; "
       "escribile a nico ejemplar al +54 9 11 5555 0101 o a tomi@ejemplo.org. "
       "El portal es https://portal.casa-ejemplo.net/chat y la luz está en 192.168.1.40 "
       "(aa:bb:cc:dd:ee:ff), en -34.60372, -58.38157. Mi login es 999000111. "
       "Mirá https://es.wikipedia.org/wiki/Luz y la de casa y el trabajo.")
out = red.text(raw)
check("no known name survives, in any case or accent", red.survivors(out) == 0, out)
for shape in ("@", "192.168", "aa:bb", "-34.6", "5555", "999000111", "casa-ejemplo"):
    check(f"«{shape}» is gone", shape not in out, out)
bare = red.text("el servicio en `pi-viejo.home:5010`, el nas.lan, api.example.org:8443 "
                "y github.com son distintos")
check("a machine named without a scheme is a host", "pi-viejo" not in bare and "nas.lan" not in bare
      and "example.org:8443" not in bare and "github.com" in bare, bare)
check("a public link keeps its host", "https://es.wikipedia.org/wiki/Luz" in out, out)
check("and ordinary words stay", "de casa y el trabajo" in out, out)
check("the same name is the same token every time",
      red.text("Tomi") == red.text("tomi") == R.Redactor(k, b"k" * 32).text("TOMI"))
check("and a different salt makes a different token",
      red.text("Tomi") != R.Redactor(k, b"j" * 32).text("Tomi"))
check("a name inside a word is not a name", red.text("Tomillo y romero") == "Tomillo y romero",
      red.text("Tomillo y romero"))

print("\nthe local model's pass, and what it may not do")
m = R.Redactor(k, b"k" * 32, names_model=lambda t: ["Ricardo Gutiérrez", "casa", "[persona-0000]", "x"])
out = m.text("Voy con Ricardo Gutiérrez a casa.")
check("a name no list knows becomes a token", "Ricardo" not in out and "[nombre-" in out, out)
check("but a generic word it offers is left alone", "a casa" in out, out)
m = R.Redactor(k, b"k" * 32, names_model=lambda t: ["LIGHTS_API_URL", "lights/SKILL.md", "main.py",
                                                     "get_forecast()", "HTTP"])
out = m.text("La skill lee LIGHTS_API_URL en lights/SKILL.md y main.py llama get_forecast() por HTTP.")
check("and nor is code: variables, files, calls", "[nombre-" not in out, out)

print("\nthe guard")
g = R.Redactor(k, b"k" * 32, sanitize=lambda t: t)
g._table = []  # a redaction that forgot everything
ep = g.episode({"request": "hola Tomi", "answer": "hola"}, ("request", "answer"))
check("an episode with a surviving name is withheld", ep is None and g.withheld == 1)
ep = red.episode({"request": "hola Tomi", "feedback": {"rating": "down", "note": "Mora no estaba"},
                  "answer": "hola"}, ("request", "answer", "feedback"))
check("a redacted one passes, note included", ep is not None and "Mora" not in ep["feedback"]["note"]
      and ep["feedback"]["rating"] == "down", ep)

# --- collect -----------------------------------------------------------------
print("\ncollecting a day")
hist = state / "home-core" / "history" / LOGIN
hist.mkdir(parents=True)
(hist / "designer").mkdir()
ms = 1000


def msg(role, text, t, **kw):
    return {"role": role, "text": text, "ts": t * ms, **kw}


(hist / f"{DAY}.json").write_text(json.dumps([
    msg("user", "prendé Oficina Tomi", T0),
    msg("bot", "Listo, prendida.", T0 + 20, feedback={"rating": "down", "note": "no prendió"}),
    msg("user", "¿qué hora es?", T0 + 600),
    msg("bot", "Son las 10.", T0 + 605),
    msg("user", "armá un plan de estudio largo", T0 + 1200),
    msg("bot", "Empiezo por…", T0 + 1260, interrupted=True),
    msg("bot", "Hora de la loza", T0 + 1700, conv=None),
    msg("user", "cuánto cuesta el pasaje a Rosario", T0 + 1800),
    msg("bot", "No sé.", T0 + 1810),
    msg("user", "no, buscalo en la web", T0 + 1840),
]), encoding="utf-8")
(hist / "designer" / f"{DAY}.json").write_text(json.dumps([
    msg("user", "un afiche", T0 + 3000), msg("bot", "Acá está.", T0 + 3100)]), encoding="utf-8")
con = sqlite3.connect(data / "usage.db")
con.executescript("""
    CREATE TABLE token_usage (id INTEGER PRIMARY KEY, username TEXT, ts INTEGER, day TEXT,
        scope TEXT, model TEXT, prompt_tokens INTEGER, tool_names TEXT DEFAULT '', tier TEXT DEFAULT '',
        stop_reason TEXT DEFAULT '', turn_id TEXT DEFAULT '', latency_ms INTEGER,
        call_errors INTEGER DEFAULT 0, tool_errors INTEGER DEFAULT 0, escalated INTEGER DEFAULT 0,
        escalated_from TEXT DEFAULT '', label TEXT DEFAULT '');
    CREATE TABLE turn_events (id INTEGER PRIMARY KEY, turn_id TEXT, username TEXT, ts INTEGER,
        day TEXT, scope TEXT, code TEXT, n INTEGER);
""")
rows = [  # (ts, scope, model, stop, turn, latency, call_err, tool_err, escalated, tools)
    (T0 + 18, "", "cheap", "max_iterations", "aa01", 9000, 0, 1, 0, "skill:lights"),
    (T0 + 20, "", "strong", "completed", "aa01", 4000, 0, 0, 1, "skill:lights"),
    (T0 + 604, "", "cheap", "completed", "bb02", 1500, 0, 0, 0, ""),
    (T0 + 1809, "", "cheap", "completed", "cc03", 2000, 0, 0, 0, ""),
    (T0 + 3099, "dsg", "sol", "completed", "dd04", 95000, 0, 0, 0, "document"),
    (T0 + 4000, "ev-task", "local", "empty_final_response", "ee05", 3000, 1, 0, 0, ""),
    (T0 + 4100, "ev-heartbeat", "local", "", "", None, 0, 0, 0, ""),
]
for r in rows:
    con.execute("INSERT INTO token_usage (username, ts, day, scope, model, stop_reason, turn_id, "
                "latency_ms, call_errors, tool_errors, escalated, tool_names) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (LOGIN, r[0], DAY) + r[1:])
con.execute("INSERT INTO turn_events (turn_id, username, ts, day, scope, code, n) "
            "VALUES ('aa01', ?, ?, ?, '', 'parse:dsml', 2)", (LOGIN, T0 + 18, DAY))
con.commit()
# A light and a fan, switched in 32 s and six calls: it worked, nobody
# complained, and it is the slowest thing in the house that day.
(hist / f"{DAY}.json").write_text(json.dumps(json.loads((hist / f"{DAY}.json").read_text())
    + [msg("user", "apagá el ventilador y prendé Luz Paula", T0 + 2400),
       msg("bot", "Listo.", T0 + 2432)]), encoding="utf-8")
con.execute("INSERT INTO token_usage (username, ts, day, scope, model, stop_reason, turn_id, "
            "latency_ms, tool_names, label) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (LOGIN, T0 + 2431, DAY, "", "cheap", "completed", "ff06", 32000,
             "find,find,find,set,find,ha_live,ha_live,ha_on", "action"))
con.execute("INSERT INTO token_usage (username, ts, day, scope, model, stop_reason, turn_id, "
            "latency_ms, tool_names, label) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (LOGIN, T0 + 604, DAY, "", "cheap", "completed", "", 1200, "", "chat"))
con.commit()

# A usage.db from before turn_errors: the collector still reads it.
_old = C.collect(state, DAY, sample=0.0)
check("a usage.db with no turn_errors table still collects, with no words",
      _old and all(e["errors"] == [] for e in _old), len(_old))
con.executescript("""
    CREATE TABLE turn_errors (id INTEGER PRIMARY KEY, turn_id TEXT, username TEXT, ts INTEGER,
        day TEXT, scope TEXT, text TEXT);
""")
for tid, text in [("ee05", "model local: 400 invalid_request_error: thinking block bound elsewhere"),
                  ("ee05", "model local: 400 invalid_request_error: thinking block bound elsewhere"),
                  ("ee05", "tool read_file: File not found: MORNING.md")]:
    con.execute("INSERT INTO turn_errors (turn_id, username, ts, day, scope, text) "
                "VALUES (?, ?, ?, ?, 'ev-task', ?)", (tid, LOGIN, T0 + 4000, DAY, text))
con.commit()

eps = C.collect(state, DAY, sample=0.0)
by = {e["request"] or e["scope"]: e for e in eps}
check("a failed turn carries its errors in words, each once, in order",
      by.get("ev-task", {}).get("errors") == [
          "model local: 400 invalid_request_error: thinking block bound elsewhere",
          "tool read_file: File not found: MORNING.md"], by.get("ev-task"))
first = by.get("prendé Oficina Tomi")
check("a 👎 answer is an episode", first is not None, list(by))
check("its two billed rows are one turn", first and first["models"] == ["cheap", "strong"]
      and first["stop_reasons"] == ["max_iterations", "completed"], first)
check("with the runner's codes", first and first["events"] == {"parse:dsml": 2}, first)
check("and its signals, worst first", first and first["signals"][:1] == ["thumbs_down"]
      and {"stop:max_iterations", "tool_error", "escalated", "event:parse"} <= set(first["signals"]),
      first and first["signals"])
slowfan = by.get("apagá el ventilador y prendé Luz Paula")
check("an action that took 32 s is slow for an action, though nowhere near 90 s",
      slowfan and "slow_action" in slowfan["signals"] and "slow" not in slowfan["signals"],
      slowfan and slowfan["signals"])
check("and eight calls for it is too many", slowfan and "many_calls_action" in slowfan["signals"])
check("a clean, unrated answer is not kept at sample 0", "¿qué hora es?" not in by, list(by))
check("a Stop is a signal", "stopped" in by["armá un plan de estudio largo"]["signals"])
check("«no, …» right after is a correction",
      by["cuánto cuesta el pasaje a Rosario"]["followup"] == "correction"
      and by["cuánto cuesta el pasaje a Rosario"]["next"] == "no, buscalo en la web")
check("a turn carries what came just before it in its conversation",
      by["cuánto cuesta el pasaje a Rosario"]["before"] == "Hora de la loza"
      and by["prendé Oficina Tomi"]["before"] == "", by["cuánto cuesta el pasaje a Rosario"])
check("a profession's turn joins its own scope, and a slow one says so",
      by["un afiche"]["scope"] == "dsg" and "slow" in by["un afiche"]["signals"], by.get("un afiche"))
check("a failed turn nobody reads in the chat is kept from its usage alone",
      "ev-task" in by and "stop:empty_final_response" in by["ev-task"]["signals"], list(by))
check("a heartbeat with nothing wrong is not", "ev-heartbeat" not in by)
all_eps = C.collect(state, DAY, sample=1.0)
check("sampling keeps the clean ones too, and says they were sampled",
      any(e["request"] == "¿qué hora es?" and e["sampled"] for e in all_eps))
check("but never a heartbeat", not any(e["scope"] == "ev-heartbeat" for e in all_eps))
check("the day before is empty, not an error", C.collect(state, "2026-09-28") == [])

print("\nthe professions' folders, old names included, agree with the portal")
import re as _re  # noqa: E402
_portal = (HERE.parent / "services" / "home-core" / "local" / "app.py").read_text(encoding="utf-8")
_spaces = dict(_re.findall(r"'(\w+)': \{\s*'dir': '\w+', 'scope': '(\w+)'", _portal))
_aliases = dict(_re.findall(r"'(\w+)': '(\w+)'", _portal[_portal.index("CHAT_SPACE_ALIASES = {"):
                                                           _portal.index("CHAT_MODE_ALIASES")]))
check("every profession the portal has maps to its scope", _spaces and all(
      C.scope_of_folder(space) == scope for space, scope in _spaces.items()), (_spaces, C.SPACE_SCOPES))
check("and every old folder name to the same one", _aliases and all(
      C.scope_of_folder(old) == _spaces[new] for old, new in _aliases.items()), _aliases)
(hist / "programador").mkdir()
(hist / "programador" / f"{DAY}.json").write_text(json.dumps([
    msg("user", "revisá el deploy", T0 + 5000), msg("bot", "No pude.", T0 + 5010, interrupted=True)]),
    encoding="utf-8")
check("a Programmer turn in the old folder is a `dev` episode",
      any(e["scope"] == "dev" and e["request"] == "revisá el deploy" for e in C.collect(state, DAY, sample=0.0)))
_rev = {**msg("user", "This is the nightly review of yesterday's turns", T0 + 6000), "conv": 111}
_old = {**msg("bot", "Instalo arduino-cli y compilo.", T0 + 6500, interrupted=True), "conv": 99}
(hist / "programador" / f"{DAY}.json").write_text(json.dumps([
    _rev, {**msg("bot", '{"summary": "..."}', T0 + 6100), "conv": 111}, _old]), encoding="utf-8")
_ard = next(e for e in C.collect(state, DAY, sample=0.0) if "arduino" in e["answer"])
check("a reply is paired with its own conversation's question, not the one before it in the file",
      _ard["request"] == "" and _ard["answer"].startswith("Instalo"), _ard)

print("\nthe command, end to end, on the scratch tree")
os.environ["HOME_STACK_IMPROVE_DIR"] = str(tmp / "improve")
import cli  # noqa: E402
cli.live_config = lambda: {**cfg, "paths": {"state": str(state)}, "site": {"timezone": "UTC"}}
rc = cli.main(["collect", "--day", DAY, "--no-model", "--sample", "0"])
inbox = (tmp / "improve" / "inbox" / f"{DAY}.jsonl").read_text(encoding="utf-8")
check("it writes the inbox", rc == 0 and inbox.count("\n") == len(C.collect(state, DAY, sample=0.0)), inbox[:200])
check("with no login and no name in it", LOGIN not in inbox and "Tomi" not in inbox
      and "member-" in inbox, inbox[:300])
check("readable by this user alone",
      oct((tmp / "improve" / "inbox").stat().st_mode & 0o777) == "0o700"
      and oct((tmp / "improve" / "inbox" / f"{DAY}.jsonl").stat().st_mode & 0o777) == "0o600")
check("and the salt stays private",
      oct((tmp / "improve" / "private" / "salt").stat().st_mode & 0o777) == "0o600")

print("\nwhere a fix may be made")
import subprocess  # noqa: E402
import repos as RP  # noqa: E402
check("a GitHub remote opens on GitHub",
      RP.web_url("git@github.com:ejemplo/stack.git") == "https://github.com/ejemplo/stack")
check("an Azure DevOps one on Azure DevOps",
      RP.web_url("u@vs-ssh.visualstudio.com:v3/org/proj/repo") == "https://dev.azure.com/org/proj/_git/repo")
check("and credentials in an https remote never reach the link",
      RP.web_url("https://user:tok@git.example.org/r.git") == "https://git.example.org/r")
plug = tmp / "luces-plugin"
plug.mkdir()
(plug / "plugin.yml").write_text(
    "name: luces\ncontract: 1\nservices:\n  luces-api:\n    description: x\n    units: []\n"
    "contributes:\n  nanobot:\n    env: {LUCES_API_URL: 'http://x/api'}\n", encoding="utf-8")
for cmd in (["init", "-q"], ["remote", "add", "origin", "git@github.com:ejemplo/luces.git"]):
    subprocess.run(["git", "-C", str(plug), *cmd], check=True)
extra = tmp / "otro"
extra.mkdir()
subprocess.run(["git", "-C", str(extra), "init", "-q"], check=True)
found = RP.discover({"plugins": [str(plug), str(tmp / "no-git-here")],
                     "assistant": {"improve": {"repos": [{"path": str(extra), "about": "notas"}],
                                               "exclude": []}}})
names = {r["name"]: r for r in found}
check("the stack itself, from this checkout", any(r["kind"] == "stack" for r in found), list(names))
check("a plugin, with what it provides", names.get("luces", {}).get("provides", {}).get("env")
      == ["LUCES_API_URL"] and names["luces"]["web"] == "https://github.com/ejemplo/luces", names.get("luces"))
check("and an extra one from the config", names.get("otro", {}).get("source") == "config", list(names))
check("each says what deploying it means: a plugin, by its services",
      "luces-api" in names["luces"]["deploys"] and "./home-stack deploy" in names["luces"]["deploys"],
      names["luces"].get("deploys"))
inside = RP.discover({"assistant": {"improve": {"repos": [
    {"path": str(RP.ROOT / "deploy"), "name": "por-dentro"}]}}})
check("an extra inside this checkout is the stack, not a place of its own",
      "por-dentro" not in {r["name"] for r in inside}
      and [r["kind"] for r in inside] == ["stack"], [(r["name"], r["kind"]) for r in inside])
stack_name = next(r["name"] for r in found if r["kind"] == "stack")
found = RP.discover({"plugins": [str(plug)], "assistant": {"improve": {"exclude": ["luces", stack_name]}}})
check("exclude leaves an automatic one out", found == [], [r["name"] for r in found])

print("\na fix is made in a worktree, and committed by code")
import work as W  # noqa: E402
import checks as K  # noqa: E402


class _Ok:
    returncode = 0
    stdout = "1 passed"
    stderr = ""


def tested_commit(d, repos_, rid, name, message):
    """What the Programmer does: the test that shows the fix, its test run (a
    stand-in runner here), then commit."""
    wt_ = W.worktree(d, rid, name)
    (wt_ / f"test_fix_{rid}.py").write_text(f"def test_fix_{rid}(): assert True\n", encoding="utf-8")
    K.run_tests(d, repos_, rid, name, run=lambda *a, **k: _Ok())
    return W.commit(d, repos_, rid, name, message)
imp = tmp / "improve-work"
for cmd in (["config", "user.email", "dueno@example.org"], ["config", "user.name", "Dueño"],
            ["commit", "-q", "--allow-empty", "-m", "base"]):
    subprocess.run(["git", "-C", str(plug), *cmd], check=True)
(plug / "skill.py").write_text("BASE = 'http://viejo.home:5010/api'\n", encoding="utf-8")
subprocess.run(["git", "-C", str(plug), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(plug), "commit", "-q", "-m", "skill"], check=True)
repos = RP.discover({"plugins": [str(plug)]})
repos = [r for r in repos if r["name"] == "luces"] + [dict(r, name="pila", kind="stack")
                                                     for r in repos if r["name"] == "luces"]
wt = W.start(imp, repos[:1], "7", "luces")
check("start makes a worktree on improve/<id>, inside the pipeline's folder",
      wt == imp / "work" / "7-luces" and W._git(wt, "rev-parse", "--abbrev-ref", "HEAD") == "improve/7")
check("and the plugin's own checkout is untouched",
      W._git(plug, "rev-parse", "--abbrev-ref", "HEAD") in ("master", "main"))
check("a second start reuses it", W.start(imp, repos[:1], "7", "luces") == wt)
for bad in (("x7", "luces"), ("7", "../etc"), ("7", "otro-que-no-esta")):
    try:
        W.start(imp, repos[:1], *bad)
        check(f"refuses {bad}", False)
    except W.WorkError:
        check(f"refuses {bad}", True)
try:
    W.commit(imp, repos[:1], "7", "luces", "arreglo con mensaje")
    check("nothing changed is refused", False)
except W.WorkError as exc:
    check("nothing changed is refused", "nothing changed" in str(exc))
(wt / "skill.py").write_text("import os\nBASE = os.environ['LUCES_API_URL']\n", encoding="utf-8")
out = tested_commit(imp, repos[:1], "7", "luces", "Lights skill: no fallback to a dead host")
log = W._git(wt, "log", "-1", "--format=%ae|%B")
check("the commit is made, as the repository's owner", "dueno@example.org|" in log
      and "Fix request #7" in log, log)
check("and not on the plugin's own branch", "no fallback" not in W._git(plug, "log", "-1", "--format=%s"))
check("a message's literal \\n, from an agent's shell, becomes a newline",
      W.commit_message("Weather: sun times\\n\\nBody line one.\\nTwo.")
      == "Weather: sun times\n\nBody line one.\nTwo.")
check("but not in a message that already has real newlines",
      W.commit_message("Split on \\n\n\nbody") == "Split on \\n\n\nbody")
try:
    W.commit_message("x" * 101)
    check("a subject over 100 characters is refused", False)
except W.WorkError as exc:
    check("a subject over 100 characters is refused", "blank line" in str(exc))
check("the stack refuses changes to how it is deployed, judged or guarded",
      W.refusals("stack", [(" M", "deploy/deploy.py"), (" M", "services/nanobot/bench/cases.json"),
                           (" M", "CLAUDE.md"), (" M", "services/home-core/local/app.py")])
      and len(W.refusals("stack", [(" M", "deploy/deploy.py")])) == 1
      and W.refusals("stack", [(" M", "services/home-core/local/app.py")]) == [])
check("and anywhere, a deleted test", W.refusals("plugin", [(" D", "tests/test_x.py")]) != [])
stack = tmp / "pila"
(stack / "services" / "nanobot" / "bench").mkdir(parents=True)
(stack / "services" / "nanobot" / "bench" / "cases.json").write_text('{"routing": []}', encoding="utf-8")
(stack / "services" / "x.py").write_text("x = 1\n", encoding="utf-8")
(stack / "deploy").mkdir()
(stack / "deploy" / "sanitize.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
for cmd in (["init", "-q"], ["config", "user.email", "dueno@example.org"], ["add", "-A"],
            ["commit", "-q", "-m", "base"]):
    subprocess.run(["git", "-C", str(stack), *cmd], check=True)
srepo = {"name": "pila", "kind": "stack", "path": str(stack), "branch": W._git(stack, "rev-parse", "--abbrev-ref", "HEAD")}
swt = W.start(imp, [srepo], "8", "pila")
check("the benchmark's cases are not in the stack's worktree",
      not (swt / "services" / "nanobot" / "bench" / "cases.json").exists())
check("and their absence is not a change", W._changed(swt) == [], W._changed(swt))
(swt / "services" / "x.py").write_text("x = 2\n", encoding="utf-8")
tested_commit(imp, [srepo], "8", "pila", "Change x so the test passes")
check("so a commit there never deletes them",
      "cases.json" not in W._git(swt, "show", "--stat", "--format=", "HEAD")
      and W._git(stack, "cat-file", "-e", "improve/8:services/nanobot/bench/cases.json", check=False) == "")
(stack / "deploy" / "sanitize.py").write_text("raise SystemExit('boom')\n", encoding="utf-8")
subprocess.run(["git", "-C", str(stack), "commit", "-qam", "broken sanitizer"], check=True)
swt2 = W.start(imp, [srepo], "9", "pila")
(swt2 / "services" / "x.py").write_text("x = 3\n", encoding="utf-8")
try:
    tested_commit(imp, [srepo], "9", "pila", "Change x again for the test")
    check("a sanitizer that cannot run refuses the commit, and says so", False)
except W.WorkError as exc:
    check("a sanitizer that cannot run refuses the commit, and says so",
          "could not run" in str(exc) and "household data" not in str(exc), str(exc))
# The interpreter the suites name as ./.venv/bin/python is gitignored, so a
# worktree has none unless it is linked in -- and test_backup.py then failed on
# a missing file in every fix, which read as the fix's fault.
(stack / ".gitignore").write_text(".venv\n", encoding="utf-8")
(stack / ".venv" / "bin").mkdir(parents=True)
subprocess.run(["git", "-C", str(stack), "add", ".gitignore"], check=True)
subprocess.run(["git", "-C", str(stack), "commit", "-qm", "ignore the venv"], check=True)
(stack / ".venv" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages").mkdir(parents=True)
vwt = W.start(imp, [srepo], "18", "pila")
check("a stack worktree gets a .venv of its own, not a link to the checkout's",
      (vwt / ".venv" / "bin" / "python").exists() and not (vwt / ".venv").is_symlink())
_pth = next((vwt / ".venv").glob(f"lib/python*/site-packages/{W.WORKTREE_VENV_PTH}"), None)
check("  which reads the checkout's packages by absolute path",
      _pth is not None and str(stack / ".venv") in _pth.read_text(encoding="utf-8"))
check("  and has no pip to install into anything",
      not list((vwt / ".venv" / "bin").glob("pip*")))
_probe = subprocess.run([str(vwt / ".venv" / "bin" / "python"), "-c", "import sys; print(sys.prefix)"],
                        capture_output=True, text=True)
check("  and runs, as itself", _probe.returncode == 0
      and Path(_probe.stdout.strip()).resolve() == (vwt / ".venv").resolve(), _probe)
check("  and is not a change", W._changed(vwt) == [], W._changed(vwt))
shutil.rmtree(vwt / ".venv")
(vwt / ".venv").symlink_to(stack / ".venv")
check("a link left by an older version is replaced at the next start",
      W.start(imp, [srepo], "18", "pila") == vwt and not (vwt / ".venv").is_symlink()
      and (vwt / ".venv" / "bin" / "python").exists())
shutil.rmtree(vwt / ".venv")
(vwt / ".venv").symlink_to(stack / ".venv")
K.run_tests(imp, [srepo], "18", "pila", run=lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
check("  or at its next test run", not (vwt / ".venv").is_symlink())
print("\npublishing and deploying a fix, with the checks in code")
import ship as S  # noqa: E402
remote = tmp / "luces-remote.git"
subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
lp = tmp / "luces-live"
subprocess.run(["git", "clone", "-q", str(remote), str(lp)], check=True)
for cmd in (["config", "user.email", "dueno@example.org"], ["config", "user.name", "Dueño"]):
    subprocess.run(["git", "-C", str(lp), *cmd], check=True)
(lp / "skill.py").write_text("BASE = 'http://viejo.home:5010/api'\n", encoding="utf-8")
subprocess.run(["git", "-C", str(lp), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(lp), "commit", "-q", "-m", "base"], check=True)
br = W._git(lp, "rev-parse", "--abbrev-ref", "HEAD")
subprocess.run(["git", "-C", str(lp), "push", "-q", "origin", br], check=True)
lrepo = {"name": "luces2", "kind": "plugin", "path": str(lp), "branch": br, "remote": str(remote),
         "provides": {"services": ["luces-api"]}}
lwt = W.start(imp, [lrepo], "11", "luces2")
(lwt / "skill.py").write_text("import os\nBASE = os.environ['LUCES_API_URL']\n", encoding="utf-8")
try:
    S.publish(imp, [lrepo], "11", "luces2")
    check("an uncommitted fix is not published", False)
except W.WorkError as exc:
    check("an uncommitted fix is not published", "uncommitted" in str(exc), str(exc))
tested_commit(imp, [lrepo], "11", "luces2", "Lights skill: no dead fallback")
(lp / "notes.txt").write_text("somebody's work\n", encoding="utf-8")
try:
    S.publish(imp, [lrepo], "11", "luces2")
    check("a checkout with somebody's uncommitted work is not touched", False)
except W.WorkError as exc:
    check("a checkout with somebody's uncommitted work is not touched",
          "uncommitted work" in str(exc) and W._git(lp, "log", "-1", "--format=%s") == "base", str(exc))
(lp / "notes.txt").unlink()
try:
    S.deploy(imp, [lrepo], "11", "luces2", tmp, run=lambda *a, **k: None, busy=lambda: False)
    check("an unpublished fix is not deployed", False)
except W.WorkError as exc:
    check("an unpublished fix is not deployed", "not published" in str(exc), str(exc))
out = S.publish(imp, [lrepo], "11", "luces2")
check("publishing fast-forwards the plugin's checkout",
      W._git(lp, "log", "-1", "--format=%s") == "Lights skill: no dead fallback", out)
check("and pushes it to the plugin's remote", "pushed to origin" in out
      and W._git(remote, "log", "-1", "--format=%s", br) == "Lights skill: no dead fallback", out)
try:
    S.publish(imp, [lrepo], "11", "luces2")
    check("publishing twice is refused, not repeated", False)
except W.WorkError as exc:
    check("publishing twice is refused, not repeated", "nothing" in str(exc), str(exc))
import guard as G  # noqa: E402
import time as _time  # noqa: E402


def say(state_root, rid, *msgs):
    """A fix request's conversation, as the portal files it: (role, text) pairs,
    now, in order, under a request row for 999000111."""
    dbp = state_root / "home-core" / "data"
    dbp.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(dbp / "improve.db")
    c.execute("CREATE TABLE IF NOT EXISTS improve_requests (id INTEGER PRIMARY KEY, username TEXT, "
              "created_at INTEGER, problem TEXT, context TEXT, status TEXT, day TEXT, conv INTEGER, origin TEXT)")
    c.execute("INSERT OR REPLACE INTO improve_requests (id, username, conv, day, status) VALUES (?,?,?,?,?)",
              (int(rid), "999000111", 1790000000000 + int(rid), "2026-09-29", "investigating"))
    c.commit(); c.close()
    hdir = state_root / "home-core" / "history" / "999000111" / "programmer"
    hdir.mkdir(parents=True, exist_ok=True)
    f = hdir / "2026-09-29.json"
    old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    now = int(_time.time() * 1000) + 1000
    for i, (role, text) in enumerate(msgs):
        old.append({"role": role, "text": text, "ts": now + i, "conv": 1790000000000 + int(rid)})
    f.write_text(json.dumps(old), encoding="utf-8")


print("\napprovals are read from the fix request's conversation")
say(tmp, "11", ("bot", "Listo, commiteado. ¿Lo publico?"), ("user", "Sí"))
check("a yes to the Programmer's own question counts",
      G.approved(tmp, "999000111", 1790000000011, 0, "publish"))
check("but only for what it asked about", not G.approved(tmp, "999000111", 1790000000011, 0, "deploy"))
say(tmp, "11", ("user", "Publicá y desplegá"))
check("words that ask for it count, for both",
      G.approved(tmp, "999000111", 1790000000011, 0, "publish")
      and G.approved(tmp, "999000111", 1790000000011, 0, "deploy"))
check("nothing said since the last commit is no approval",
      not G.approved(tmp, "999000111", 1790000000011, int(_time.time() * 1000) + 10 ** 6, "publish"))
say(tmp, "12", ("user", "Publicá"), ("bot", "¿Seguro?"), ("user", "esperá, primero mostrame el diff"))
check("the latest word decides: 'wait' after 'publish' is not a yes",
      not G.approved(tmp, "999000111", 1790000000012, 0, "publish"))
say(tmp, "12", ("user", "Ahora sí, publicá y desplegá"))
opening = ("Fix request #13, made from this conversation:\n\n> add two actions\n\n"
           "5. Tell me what changed and how to check it, and stop. Publish and deploy only when I say so.")
say(tmp, "13", ("bot", "Listo, commiteado. ¿Lo publico y despliego?"), ("user", "Sí"),
    ("bot", "improve publish se negó: no conversation"), ("user", "Creá el pedido"), ("user", opening))
check("a request's own opening, made after the commit, is not the person asking",
      not G.approved(tmp, "999000111", 1790000000013, 0, "publish")
      and not G.approved(tmp, "999000111", 1790000000013, 0, "deploy"))
say(tmp, "13", ("bot", "Es el pedido #13. ¿Lo publico?"), ("user", "Sí"))
check("and a yes after it is",
      G.approved(tmp, "999000111", 1790000000013, 0, "publish")
      and not G.approved(tmp, "999000111", 1790000000013, 0, "deploy"))
say(tmp, "14", ("user", "Fix request #14, asked of Alfred:\n\n> la luz\n\nPublish and deploy only when I say so."))
check("nor is the opening of one Alfred filed",
      not G.approved(tmp, "999000111", 1790000000014, 0, "publish"))
rb = tmp / "rebased-wt"
rb.mkdir()
_now = int(_time.time())
for cmd, env in ((["init", "-q"], {}), (["config", "user.email", "dueno@example.org"], {}),
                 (["config", "user.name", "Dueño"], {}),
                 (["commit", "-q", "--allow-empty", "-m", "the fix, rebased after the yes"],
                  {"GIT_AUTHOR_DATE": f"{_now - 3600} +0000", "GIT_COMMITTER_DATE": f"{_now + 3600} +0000"})):
    subprocess.run(["git", "-C", str(rb), *cmd], check=True, env={**os.environ, **env})
say(tmp, "15", ("bot", "Listo, commiteado. ¿Lo publico?"), ("user", "Sí"))
try:
    G.require_approval(tmp, "15", rb, "publish")
    check("a yes given before publish rebased the fix still counts: it was given after the fix was written", True)
except W.WorkError as exc:
    check("a yes given before publish rebased the fix still counts: it was given after the fix was written",
          False, str(exc))
check("the Programmer's own words are never an approval",
      not G.approved(tmp, "999000111", 1790000000099, 0, "publish"))
check("code without a test is refused, a test without code is fine",
      G.needs_test(["services/x/app.py"]) and not G.needs_test(["services/x/app.py", "services/x/test_app.py"])
      and not G.needs_test(["docs/x.md", "i18n/en.json"]))
leak_wt = W.start(imp, [lrepo], "17", "luces2")
(leak_wt / "cfg.py").write_text("TOKEN = 'sk-ant-" + "a" * 30 + "'\n", encoding="utf-8")
check("a key-shaped string in a new file is a leak, named by kind and file, never by value",
      G.leaks(leak_wt, {}) and "cfg.py" in G.leaks(leak_wt, {})[0] and "sk-ant" not in " ".join(G.leaks(leak_wt, {})),
      G.leaks(leak_wt, {}))
envd = tmp / "cfgdir"
envd.mkdir(exist_ok=True)
(envd / "smart-home-bot.env").write_text("NANOGPT_API_KEY=abcdefghij0123456789xyz\n", encoding="utf-8")
(leak_wt / "cfg.py").write_text("KEY = 'abcdefghij0123456789xyz'\n", encoding="utf-8")
check("and so is this machine's real credential",
      any("NANOGPT_API_KEY" in x for x in G.leaks(leak_wt, {"paths": {"config": str(envd)}})))
try:
    W.commit(imp, [lrepo], "17", "luces2", "Commit a credential", {"paths": {"config": str(envd)}})
    check("and the commit refuses it", False)
except W.WorkError as exc:
    check("and the commit refuses it", "credential NANOGPT_API_KEY" in str(exc) and "abcdefghij" not in str(exc), str(exc))

ran = []


class _R:
    returncode = 0
    stdout = "ok  all 1 service(s) deployed and answering\n"


out = S.deploy(imp, [lrepo], "11", "luces2", tmp, run=lambda argv, **k: ran.append(argv) or _R(),
               busy=lambda: False)
check("deploying runs the deployer for the plugin's services, and not admin",
      [a[2] for a in ran] == ["luces-api"] and "luces-api: ok" in out, (ran, out))
try:
    S.deploy(imp, [lrepo], "11", "luces2", tmp, run=lambda *a, **k: _R(), busy=lambda: True)
    check("not beside another deploy", False)
except W.WorkError as exc:
    check("not beside another deploy", "another deploy" in str(exc))
(tmp / "admin" / "bench").mkdir(parents=True)
(tmp / "admin" / "bench" / "job.json").write_text('{"running": true}', encoding="utf-8")
try:
    S.deploy(imp, [lrepo], "11", "luces2", tmp, run=lambda *a, **k: _R(), busy=lambda: False)
    check("nor during a benchmark", False)
except W.WorkError as exc:
    check("nor during a benchmark", "benchmark" in str(exc))
(tmp / "admin" / "bench" / "job.json").write_text('{"running": false}', encoding="utf-8")

# The stack: published by fast-forward only, deployed by the files it changed, admin last.
(stack / "deploy" / "sanitize.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
(stack / "deploy" / "manifest.yml").write_text(
    "services:\n  portal:\n    units: [{dir: services/portal}]\n"
    "  otro:\n    units: [{dir: services/otro}]\n", encoding="utf-8")
(stack / "services" / "portal").mkdir()
(stack / "services" / "portal" / "app.py").write_text("x = 1\n", encoding="utf-8")
subprocess.run(["git", "-C", str(stack), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(stack), "commit", "-qm", "portal"], check=True)
swt3 = W.start(imp, [srepo], "12", "pila")
(swt3 / "services" / "portal" / "app.py").write_text("x = 2\n", encoding="utf-8")
tested_commit(imp, [srepo], "12", "pila", "Portal: x is two")
out = S.publish(imp, [srepo], "12", "pila")
check("this stack is published by fast-forward and never pushed",
      "never pushes" in out and W._git(stack, "log", "-1", "--format=%s") == "Portal: x is two", out)
ran.clear()
out = S.deploy(imp, [srepo], "12", "pila", tmp, run=lambda argv, **k: ran.append(argv) or _R(),
               busy=lambda: False)
check("its deploy is the services the fix touched, then admin last",
      [a[2] for a in ran] == ["portal", "admin"], [a[2] for a in ran])
(stack / "services" / "otro.txt").write_text("sin commitear\n", encoding="utf-8")
try:
    S.deploy(imp, [srepo], "12", "pila", tmp, run=lambda *a, **k: _R(), busy=lambda: False)
    check("and never from a stack checkout with uncommitted work", False)
except W.WorkError as exc:
    check("and never from a stack checkout with uncommitted work", "uncommitted" in str(exc))
(stack / "services" / "otro.txt").unlink()
# Published the CLAUDE.md way: a pull request, then `git pull --rebase` -- the
# checkout holds a copy of the fix's commit, not the commit itself.
_fix = W._git(stack, "rev-parse", "HEAD")
subprocess.run(["git", "-C", str(stack), "reset", "-q", "--hard", "HEAD~1"], check=True)
try:
    S.deploy(imp, [srepo], "12", "pila", tmp, run=lambda *a, **k: _R(), busy=lambda: False)
    check("a fix the checkout does not have is still not deployed", False)
except W.WorkError as exc:
    check("a fix the checkout does not have is still not deployed", "not published" in str(exc))
(stack / "services" / "otro").mkdir(exist_ok=True)
(stack / "services" / "otro" / "y.py").write_text("y = 1\n", encoding="utf-8")
subprocess.run(["git", "-C", str(stack), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(stack), "commit", "-qm", "merged meanwhile"], check=True)
subprocess.run(["git", "-C", str(stack), "-c", "user.name=Dueño", "cherry-pick", _fix],
               check=True, capture_output=True)
ran.clear()
S.deploy(imp, [srepo], "12", "pila", tmp, run=lambda argv, **k: ran.append(argv) or _R(),
         busy=lambda: False)
check("but one it holds as a copy, after a rebase onto the merged PR, is",
      W._git(stack, "rev-parse", "HEAD") != _fix and [a[2] for a in ran] == ["portal", "admin"],
      [a[2] for a in ran])

print("\nthe fix requests, as the portal filed them")
import sqlite3 as _sq  # noqa: E402
(state / "home-core" / "data").mkdir(parents=True, exist_ok=True)
_c = _sq.connect(state / "home-core" / "data" / "improve.db")
_c.executescript("""CREATE TABLE improve_requests (id INTEGER PRIMARY KEY, username TEXT, created_at INTEGER,
    problem TEXT, context TEXT, status TEXT, day TEXT, conv INTEGER);
    INSERT INTO improve_requests VALUES (1, '999000111', 1790690000, 'la luz', '', 'closed', '', 0);
    INSERT INTO improve_requests VALUES (2, '999000222', 1790690100, 'otra cosa', '', 'open', '', 0);
    INSERT INTO improve_requests VALUES (3, '999000111', 1790690200, 'el clima', '', 'investigating', '', 0);""")
_c.commit(); _c.close()
check("newest first, and only that person's when asked",
      [q["id"] for q in cli.requests(state, "999000111")] == [3, 1]
      and [q["id"] for q in cli.requests(state)] == [3, 2, 1])
check("and no database is no requests, not an error", cli.requests(tmp / "nada") == [])
check("a worktree starts only for a request the portal filed",
      cli.filed(state, "3") and not cli.filed(state, "11") and not cli.filed(state, "x; rm")
      and not cli.filed(tmp / "nada", "3"))
check("and the refusal says how to get one",
      "ask Alfred for it in the chat" in cli.NOT_FILED and "#{rid}" in cli.NOT_FILED)

print("\nclosing a fix request")
_closed = []
def _fake_post(login):
    def post(path, body):
        _closed.append((login, path, body))
        return {"ok": True, "id": int(path.split("/")[-2]), "was": "open", "now": body["status"], "problem": "x"}
    return post
_out = cli.close(state, 2, "obsolete", "  from the old\nchat model;  not seen since ", post=_fake_post)
check("it asks the portal, as the request's owner, with the status and why in one line",
      _closed == [("999000222", "/improve/api/requests/2/close",
                   {"status": "obsolete", "note": "from the old chat model; not seen since"})]
      and _out["now"] == "obsolete", _closed)
for _bad, _why in (((2, "deleted", "x"), "close as one of"), ((2, "fixed", "  "), "say why"),
                   ((99, "fixed", "x"), "no fix request #99")):
    try:
        cli.close(state, *_bad, post=_fake_post)
        check(f"and refuses {_bad}", False)
    except ValueError as e:
        check(f"and refuses {_bad}", _why in str(e), e)
try:
    cli.close(state, 3, "fixed", "x", post=lambda login: (lambda p, b: {"ok": False, "error": "nope"}))
    check("a refusal from the portal is an error, not a success", False)
except ValueError as e:
    check("a refusal from the portal is an error, not a success", "nope" in str(e), e)

print("\nwhen the checkout moved on while the fix was made")
mv_wt = W.start(imp, [lrepo], "15", "luces2")
(mv_wt / "nuevo.py").write_text("y = 1\n", encoding="utf-8")
tested_commit(imp, [lrepo], "15", "luces2", "Add nuevo.py for the moved-on test")
(lp / "otro.py").write_text("z = 1\n", encoding="utf-8")
subprocess.run(["git", "-C", str(lp), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(lp), "commit", "-qm", "somebody else's commit"], check=True)
try:
    S.publish(imp, [lrepo], "15", "luces2")
    check("publish rebases the fix on top, and asks for the tests again", False)
except W.WorkError as exc:
    check("publish rebases the fix on top, and asks for the tests again",
          "rebased" in str(exc) and "improve test 15" in str(exc)
          and W._git(mv_wt, "log", "-2", "--format=%s").splitlines()[1] == "somebody else's commit"
          and W._git(lp, "log", "-1", "--format=%s") == "somebody else's commit", str(exc))
try:
    S.publish(imp, [lrepo], "15", "luces2")
    check("and will not publish the untested combination", False)
except W.WorkError as exc:
    check("and will not publish the untested combination", "other code than what would be published" in str(exc), str(exc))
K.run_tests(imp, [lrepo], "15", "luces2", run=lambda *a, **k: _Ok())
out = S.publish(imp, [lrepo], "15", "luces2")
check("tested again, it publishes on top of the other commit",
      W._git(lp, "log", "-2", "--format=%s").splitlines() == ["Add nuevo.py for the moved-on test",
                                                             "somebody else's commit"], out)
cf_wt = W.start(imp, [lrepo], "16", "luces2")
(cf_wt / "skill.py").write_text("x = 'del arreglo'\n", encoding="utf-8")
tested_commit(imp, [lrepo], "16", "luces2", "Change skill.py one way")
(lp / "skill.py").write_text("x = 'de otra persona'\n", encoding="utf-8")
subprocess.run(["git", "-C", str(lp), "commit", "-qam", "change skill.py the other way"], check=True)
before = W._git(cf_wt, "rev-parse", "HEAD")
try:
    S.publish(imp, [lrepo], "16", "luces2")
    check("a fix that conflicts is refused, and nothing changes", False)
except W.WorkError as exc:
    check("a fix that conflicts is refused, and nothing changes",
          "does not apply" in str(exc) and W._git(cf_wt, "rev-parse", "HEAD") == before
          and not (cf_wt / ".git").is_dir() and W._changed(cf_wt) == []
          and W._git(lp, "log", "-1", "--format=%s") == "change skill.py the other way", str(exc))
check("status lists worktrees, not the records beside them", "tests.json" not in W.status(imp, "15"))

print("\nwhat a commit has to pass: its tests, and the benchmark for behaviour")
k_wt = W.start(imp, [lrepo], "13", "luces2")
(k_wt / "skill.py").write_text("x = 'otra cosa'\n", encoding="utf-8")
try:
    W.commit(imp, [lrepo], "13", "luces2", "A change nobody tested")
    check("a change nobody tested is not committed", False)
except W.WorkError as exc:
    check("a change nobody tested is not committed", "no test run for this exact change" in str(exc))


class _Fail:
    returncode = 1
    stdout = "FAILED test_x - NameError: name 'turn_on' is not defined"
    stderr = ""


(k_wt / "test_skill.py").write_text("def test_x(): pass\n", encoding="utf-8")
rec = K.run_tests(imp, [lrepo], "13", "luces2", run=lambda *a, **k: _Fail())
check("a failing suite is found beside what changed, and recorded", rec["suites"] and not rec["ok"], rec)
try:
    W.commit(imp, [lrepo], "13", "luces2", "A change whose tests fail")
    check("a change whose tests fail is not committed", False)
except W.WorkError as exc:
    check("a change whose tests fail is not committed", "tests fail" in str(exc), str(exc))
K.run_tests(imp, [lrepo], "13", "luces2", run=lambda *a, **k: _Ok())
(k_wt / "skill.py").write_text("x = 'y otra más'\n", encoding="utf-8")
try:
    W.commit(imp, [lrepo], "13", "luces2", "Changed after it was tested")
    check("a change edited after its test run needs a new run", False)
except W.WorkError as exc:
    check("a change edited after its test run needs a new run", "no test run for this exact change" in str(exc))
check("the stack's nanobot suite runs for a runner change",
      [x[0] for x in K._suites("stack", stack, ["services/nanobot/nanobot/agent/runner.py"])] == ["nanobot"])
_t = stack / "services" / "nanobot" / "tests" / "agent"
_t.mkdir(parents=True, exist_ok=True)
(_t / "test_runner_x.py").write_text("def test_x(): pass\n", encoding="utf-8")
_argv = K._suites("stack", stack, ["services/nanobot/nanobot/agent/runner.py",
                                   "services/nanobot/tests/agent/test_runner_x.py",
                                   "services/nanobot/tests/agent/test_gone.py",
                                   "services/nanobot/tests/household/test_h.py"])[0][1]
check("it is the household suite plus the test files the change touches, not upstream's whole tree",
      _argv[-2:] == ["tests/household", "tests/agent/test_runner_x.py"], _argv)
check("and only the stack's assistant code and config call for the benchmark",
      K.touches_behaviour("stack", ["services/nanobot/nanobot/skills/weather/SKILL.md"])
      and K.touches_behaviour("stack", ["services/nanobot/config/config.json"])
      and not K.touches_behaviour("stack", ["services/home-core/local/app.py"])
      and not K.touches_behaviour("plugin", ["services/nanobot/nanobot/x.py"]))
runs = {"before": [{"summary": {"tools": {"passed": 6, "total": 7}}, "failing": []}],
        "after": [{"summary": {"tools": {"passed": 4, "total": 7}}, "failing": ["t1"]}]}
check("a role two cases worse is worse", K.compare(runs, "tools")["worse"] == ["tools"])
runs["after"][0]["summary"]["tools"]["passed"] = 5
check("one case is the noise the models make", K.compare(runs, "tools")["ok"])
calls = []


class _Doc:
    returncode = 0
    stderr = ""
    stdout = json.dumps({"summary": {"everyday": {"passed": 5, "total": 6}}, "cases": [
        {"id": "e1", "passed": True}, {"id": "e2", "passed": False}]})


def fake_docker(argv, **kw):
    calls.append(argv)
    return _Doc()


bwt = W.start(imp, [srepo], "14", "pila")
(bwt / "services" / "nanobot").mkdir(parents=True, exist_ok=True)
(bwt / "services" / "nanobot" / "nanobot").mkdir(exist_ok=True)
(bwt / "services" / "nanobot" / "nanobot" / "x.py").write_text("x = 1\n", encoding="utf-8")
rec = K.run_bench(imp, [srepo], "14", "pila", "nanobot-prueba", "nanogpt:m", "everyday", 1,
                  run=fake_docker, busy=lambda: False)
cps = [c for c in calls if c[:2] == ["docker", "cp"]]
check("the benchmark's cases come from this checkout, never the worktree",
      all(str(bwt) not in c[2] for c in cps if c[2].endswith("/bench/."))
      and any(c[2] == str(K.ROOT / "services" / "nanobot" / "bench") + "/." for c in cps), cps)
execs = [c for c in calls if c[:2] == ["docker", "exec"] and "model_bench.py" in " ".join(c)]
check("before runs the container's own code, after the worktree's, first on the path",
      len(execs) == 2 and "-e" not in execs[0] and any(a.startswith("PYTHONPATH=/tmp/improve-14-")
                                                       for a in execs[1]), execs)
check("and what comes back is totals and failing ids, not the cases",
      rec["table"]["everyday"] == {"before": 5, "after": 5, "total": 6} and rec["ok"]
      and rec["runs"]["after"][0]["failing"] == ["e2"] and "prompt" not in json.dumps(rec), rec)
try:
    K.run_bench(imp, [srepo], "14", "pila", "c", "m", "everyday; rm -rf /", 1, run=fake_docker,
                busy=lambda: False)
    check("a role list is only role names", False)
except W.WorkError:
    check("a role list is only role names", True)
try:
    K.run_bench(imp, [lrepo], "13", "luces2", "c", "m", "everyday", 1, run=fake_docker, busy=lambda: False)
    check("a plugin has no benchmark: its tests judge it", False)
except W.WorkError as exc:
    check("a plugin has no benchmark: its tests judge it", "no benchmark" in str(exc))
K.run_tests(imp, [srepo], "14", "pila", run=lambda *a, **k: _Ok())
check("a behaviour change with tests and a benchmark for this exact diff may be committed",
      K.gate(imp, dict(srepo, branch=srepo["branch"]), "14", bwt) == [],
      K.gate(imp, srepo, "14", bwt))
(bwt / "services" / "nanobot" / "nanobot" / "x.py").write_text("x = 2\n", encoding="utf-8")
check("and edited afterwards, it needs both again",
      len(K.gate(imp, srepo, "14", bwt)) == 2, K.gate(imp, srepo, "14", bwt))

print("\nnumbers, not the assistant's word")
import measure as M  # noqa: E402
_u = sqlite3.connect(data / "usage.db")
for _col in ("cached_tokens", "completion_tokens"):
    _u.execute(f"ALTER TABLE token_usage ADD COLUMN {_col} INTEGER DEFAULT 0")
_u.commit(); _u.close()
out = M.usage(state, days=10000)
check("usage by scope and model", "deepseek" not in out and "cheap" in out and "strong" in out, out)
check("how turns ended", "max_iterations" in M.stops(state, days=10000))
check("and the runner's codes", "parse:dsml" in M.events(state, days=10000))
check("which tools", "skill:lights" in M.tools(state, days=10000))

print("\nwhat the Programmer reads first")
# A checkout of its own, so this reads the same from the working checkout and
# from a fix's worktree (where the real ROOT is a linked worktree, and is
# refused on purpose -- see write_shim).
_checkout = tmp / "checkout"
(_checkout / ".git").mkdir(parents=True)
(_checkout / ".venv" / "bin").mkdir(parents=True)
(_checkout / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
_real_root, W.ROOT = W.ROOT, _checkout
dd = cli.improve_dir({"paths": {"state": str(state)}})
check("the map and the rules, beside the inbox",
      (dd / "docs" / "MAP.md").exists() and (dd / "docs" / "CLAUDE.md").exists()
      and (dd / "docs" / "RULES.md").exists())
check("and the lessons, seeded once", "A claim the assistant makes about itself is a lead"
      in (dd / "lessons.md").read_text(encoding="utf-8"))
(dd / "lessons.md").write_text("# Lessons\n- una lección de la casa\n", encoding="utf-8")
cli.improve_dir({"paths": {"state": str(state)}})
check("and never reseeded over the household's own",
      (dd / "lessons.md").read_text(encoding="utf-8") == "# Lessons\n- una lección de la casa\n")

shim = W.write_shim(imp)
check("the Programmer's shim lives in the pipeline's folder and runs this cli",
      shim == imp / "bin" / "improve" and "deploy/improve/cli.py" in shim.read_text()
      and str(_checkout) in shim.read_text() and os.access(shim, os.X_OK))
W.ROOT = _real_root
_good = shim.read_text()
_copy = tmp / "copia-desplegada"
(_copy / "deploy" / "improve").mkdir(parents=True)
check("a copy with no .venv leaves the shim alone",
      W.write_shim(imp, root=_copy) is None and shim.read_text() == _good, shim.read_text())
# A fix's worktree -- a real `git worktree`, with a .venv that has an
# interpreter, as every stack worktree has. Its cli is code the Programmer is
# writing.
_main = tmp / "repo-principal"
_main.mkdir()
for cmd in (["init", "-q"], ["config", "user.email", "dueno@example.org"],
            ["config", "user.name", "Dueño"], ["commit", "-q", "--allow-empty", "-m", "base"]):
    subprocess.run(["git", "-C", str(_main), *cmd], check=True)
_wt = tmp / "work" / "30-stack"
_wt.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["git", "-C", str(_main), "worktree", "add", "-q", "-b", "improve/30", str(_wt)],
               check=True)
(_wt / ".venv" / "bin").mkdir(parents=True)
(_wt / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
check("a worktree, .venv and all, leaves the shim alone",
      W.write_shim(imp, root=_wt) is None and shim.read_text() == _good, shim.read_text())
# A checkout whose .git is a file for another reason is still the checkout.
_sep = tmp / "separado"
_sep.mkdir()
subprocess.run(["git", "init", "-q", f"--separate-git-dir={tmp / 'separado.git'}", str(_sep)],
               check=True)
(_sep / ".venv" / "bin").mkdir(parents=True)
(_sep / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
check("a checkout with a separate git dir still writes the shim",
      W.write_shim(imp, root=_sep) is not None and str(_sep) in shim.read_text())
W.write_shim(imp, root=_checkout)

print("\nplugins that share one git repository")
# Two invented plugins, each in its own folder of one repository with a remote.
# Listed by the repository alone, only the first survived and the Programmer was
# told the second was not a place a fix could go.
ext_remote = tmp / "extensiones-remote.git"
subprocess.run(["git", "init", "-q", "--bare", str(ext_remote)], check=True)
ext = tmp / "extensiones"
subprocess.run(["git", "clone", "-q", str(ext_remote), str(ext)], check=True)
for cmd in (["config", "user.email", "dueno@example.org"], ["config", "user.name", "Dueño"]):
    subprocess.run(["git", "-C", str(ext), *cmd], check=True)
for pname, svc in (("riego", "riego-api"), ("piscina", "piscina-api")):
    (ext / pname).mkdir()
    (ext / pname / "plugin.yml").write_text(
        f"name: {pname}\ncontract: 1\nservices:\n  {svc}:\n    description: x\n    units: []\n"
        f"tests: python3 -c 'import os; open(\"ran-here\", \"w\").write(os.getcwd())'\n",
        encoding="utf-8")
    (ext / pname / "app.py").write_text("x = 1\n", encoding="utf-8")
subprocess.run(["git", "-C", str(ext), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(ext), "commit", "-q", "-m", "base"], check=True)
ebr = W._git(ext, "rev-parse", "--abbrev-ref", "HEAD")
subprocess.run(["git", "-C", str(ext), "push", "-q", "origin", ebr], check=True)
shared = {r["name"]: r for r in RP.discover({"plugins": [str(ext / "riego"), str(ext / "piscina")]})}
check("each plugin of a shared repository is its own place a fix can go",
      {"riego", "piscina"} <= set(shared), list(shared))
check("both name the one repository, and their own folder in it",
      shared.get("riego", {}).get("path") == shared.get("piscina", {}).get("path")
      and shared["riego"]["subdir"] == "riego" and shared["piscina"]["subdir"] == "piscina",
      {k: (v.get("path"), v.get("subdir")) for k, v in shared.items()})
check("a plugin that is its whole repository has no folder",
      RP.discover({"plugins": [str(plug)]})[-1].get("subdir") == "")
check("and still one entry when the same plugin is listed twice",
      len([r for r in RP.discover({"plugins": [str(ext / "riego"), str(ext / "riego")]})
           if r["name"] == "riego"]) == 1)
srepos = [shared["riego"], shared["piscina"]]
rwt = W.start(imp, srepos, "21", "riego")
pwt = W.start(imp, srepos, "21", "piscina")
check("the same request can fix both, each on its own branch",
      W._git(rwt, "rev-parse", "--abbrev-ref", "HEAD") == "improve/21-riego"
      and W._git(pwt, "rev-parse", "--abbrev-ref", "HEAD") == "improve/21-piscina")
check("while a plugin that is its whole repository keeps improve/<id>",
      W.branch({"name": "luces", "subdir": ""}, "21") == "improve/21")
(rwt / "piscina" / "app.py").write_text("x = 'not mine'\n", encoding="utf-8")
(rwt / "riego" / "app.py").write_text("x = 2\n", encoding="utf-8")
try:
    tested_commit(imp, srepos, "21", "riego", "Riego: change x for the test")
    check("a fix may not reach into its neighbour's folder", False)
except W.WorkError as exc:
    check("a fix may not reach into its neighbour's folder",
          "piscina/app.py" in str(exc) and "outside riego" in str(exc), str(exc))
subprocess.run(["git", "-C", str(rwt), "checkout", "-q", "--", "piscina/app.py"], check=True)
(rwt / f"test_fix_21.py").unlink(missing_ok=True)
(rwt / "riego" / "test_fix_21.py").write_text("def test_fix(): assert True\n", encoding="utf-8")
rec = K.run_tests(imp, srepos, "21", "riego")
check("its tests run from its own folder, as its plugin.yml says",
      rec["ok"] and (rwt / "riego" / "ran-here").exists(), rec)
(rwt / "riego" / "ran-here").unlink()
rec = K.run_tests(imp, srepos, "21", "riego")
out = W.commit(imp, srepos, "21", "riego", "Riego: change x for the test")
check("and inside it, the commit is made", "Riego: change x" in out, out)
out = S.publish(imp, srepos, "21", "riego")
check("publishing fast-forwards the shared checkout and pushes it",
      W._git(ext, "log", "-1", "--format=%s") == "Riego: change x for the test"
      and W._git(ext_remote, "log", "-1", "--format=%s", ebr) == "Riego: change x for the test", out)
check("deploying it means its own services, not the neighbour's",
      S.services_for(shared["riego"], "21") == ["riego-api"])

print("\na staged rename is checked where it came from, too")
# `git mv` is refused to the agent, but `mv` and `git add -A` are not, and
# git reports the staged result as one rename: destination first, source after.
_rn = tmp / "renombres"
_rn.mkdir()
subprocess.run(["git", "-C", str(_rn), "init", "-q"], check=True)
for cmd in (["config", "user.email", "dueno@example.org"], ["config", "user.name", "Dueño"]):
    subprocess.run(["git", "-C", str(_rn), *cmd], check=True)
for rel in ("deploy/guardia.py", "piscina/bomba.py", "riego/app.py"):
    (_rn / rel).parent.mkdir(parents=True, exist_ok=True)
    (_rn / rel).write_text(f"# {rel}\nx = 1\n", encoding="utf-8")
subprocess.run(["git", "-C", str(_rn), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(_rn), "commit", "-q", "-m", "base"], check=True)
(_rn / "docs").mkdir()
subprocess.run(["git", "-C", str(_rn), "mv", "deploy/guardia.py", "docs/guardia.py"], check=True)
subprocess.run(["git", "-C", str(_rn), "mv", "piscina/bomba.py", "riego/bomba.py"], check=True)
_ch = W._changed(_rn)
check("both ends of a rename are listed",
      {n for _, n in _ch} >= {"docs/guardia.py", "deploy/guardia.py",
                              "riego/bomba.py", "piscina/bomba.py"}, _ch)
check("moving a protected file out of deploy/ is refused",
      any("deploy/guardia.py" in w for w in W.refusals("stack", _ch)), W.refusals("stack", _ch))
check("and moving a neighbour's file into this plugin's folder is too",
      any("piscina/bomba.py" in w for w in W.outside_plugin({"name": "riego", "subdir": "riego"},
                                                             _ch)),
      W.outside_plugin({"name": "riego", "subdir": "riego"}, _ch))
# The worktree column carries the rename too: `mv` plus `git add -N`.
_rn2 = tmp / "renombres2"
_rn2.mkdir()
for cmd in (["init", "-q"], ["config", "user.email", "dueno@example.org"], ["config", "user.name", "Dueño"]):
    subprocess.run(["git", "-C", str(_rn2), *cmd], check=True)
(_rn2 / "deploy").mkdir()
(_rn2 / "deploy" / "deploy.py").write_text("# the deployer\nx = 1\n" * 20, encoding="utf-8")
subprocess.run(["git", "-C", str(_rn2), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(_rn2), "commit", "-q", "-m", "base"], check=True)
(_rn2 / "docs").mkdir()
(_rn2 / "deploy" / "deploy.py").rename(_rn2 / "docs" / "x.py")
subprocess.run(["git", "-C", str(_rn2), "add", "-N", "docs/x.py"], check=True)
_ch2 = W._changed(_rn2)
check("a rename in the worktree column lists its source whole, not garbled",
      "deploy/deploy.py" in {n for _, n in _ch2}
      and not any(n.startswith("loy/") for _, n in _ch2), _ch2)
check("  and moving the deployer out that way is refused",
      any("deploy/deploy.py" in w for w in W.refusals("stack", _ch2)), W.refusals("stack", _ch2))
check("a rename's source is not taken for a deleted test",
      not any("a test is deleted" in w for w in W.refusals("plugin", _ch)), W.refusals("plugin", _ch))

print("\nimprove list and improve deploy agree on what is published")
# Merged through a pull request and caught up with `pull --rebase`: the fix's
# commits are in HEAD as copies, so the branch is no longer an ancestor.
_pr = tmp / "publicado"
_pr.mkdir()
subprocess.run(["git", "-C", str(_pr), "init", "-q"], check=True)
for cmd in (["config", "user.email", "dueno@example.org"], ["config", "user.name", "Dueño"]):
    subprocess.run(["git", "-C", str(_pr), *cmd], check=True)
(_pr / "a.py").write_text("x = 1\n", encoding="utf-8")
subprocess.run(["git", "-C", str(_pr), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(_pr), "commit", "-q", "-m", "base"], check=True)
_trunk = W._git(_pr, "rev-parse", "--abbrev-ref", "HEAD")
subprocess.run(["git", "-C", str(_pr), "checkout", "-q", "-b", "improve/40"], check=True)
(_pr / "a.py").write_text("x = 2\n", encoding="utf-8")
subprocess.run(["git", "-C", str(_pr), "commit", "-q", "-am",
                "Fix x\n\nFix request #40, made in the Programmer."], check=True)
subprocess.run(["git", "-C", str(_pr), "checkout", "-q", _trunk], check=True)
check("a fix not yet in the checkout has commits to publish",
      cli.fix_state(str(_pr), "improve/40", "40") == "1 commit(s) to publish",
      cli.fix_state(str(_pr), "improve/40", "40"))
(_pr / "b.py").write_text("y = 1\n", encoding="utf-8")
subprocess.run(["git", "-C", str(_pr), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(_pr), "commit", "-q", "-m", "somebody else's work"], check=True)
subprocess.run(["git", "-C", str(_pr), "cherry-pick", "improve/40"], check=True,
               capture_output=True)
check("the branch itself is no longer an ancestor",
      not S._is_ancestor(str(_pr), "improve/40", "HEAD"))
check("deploy calls the rebased copy published", S._published(str(_pr), "improve/40"))
check("and so does list", cli.fix_state(str(_pr), "improve/40", "40") == "published",
      cli.fix_state(str(_pr), "improve/40", "40"))

# --- the nightly review --------------------------------------------------------
print("\nthe nightly review")
import review as RV  # noqa: E402
_eps = [
    {"id": "a1", "scope": "", "signals": ["slow_action", "many_calls_action"], "latency_ms": 32000,
     "tools": ["find", "find", "find", "set", "ha_on"], "labels": ["action"], "models": ["cheap"],
     "request": "apagá el ventilador y prendé Luz Paula", "answer": "Listo."},
    {"id": "b2", "scope": "", "signals": ["thumbs_down"], "latency_ms": 3000, "tools": [],
     "request": "qué hora es", "answer": "no sé", "feedback": {"rating": "down", "note": "mal"}},
    {"id": "c3", "scope": "", "signals": [], "sampled": True, "request": "hola", "answer": "hola"},
]
_t = RV._episode_text({"id": "x", "signals": ["correction"], "before": "Hora de la loza",
                       "answer": "¿Cuál hiciste?\n\n:::ask\n- Loza\n:::"})
check("the review sees the message before a turn, and an answer's line breaks",
      "just before, in the chat: Hora de la loza" in _t and "¿Cuál hiciste? ⏎ :::ask ⏎ - Loza ⏎ :::" in _t, _t)
_t = RV._episode_text({"id": "y", "signals": ["llm_error"],
                       "errors": ["model m: 400 invalid_request_error: Invalid `signature`"]})
check("the review sees a failure in its own words",
      "error: model m: 400 invalid_request_error: Invalid `signature`" in _t, _t)
check("and is told to name that cause rather than guess", "do not guess" in RV.PROMPT)
check("the errors are redacted with the chat text", "errors" in cli.TEXT_FIELDS)
_p = RV.build_prompt(_eps, "counts here")
check("the prompt carries the flagged turns, worst first, and not the sampled one",
      _p.index("id b2") < _p.index("id a1") and "id c3" not in _p, _p[-400:])
_good = json.dumps({"summary": "One slow light.", "issues": [
    {"title": "Light commands take six rounds", "episodes": ["a1", "zz9"], "what_happened": "x",
     "likely_cause": "y", "where": "devices skill", "fix_idea": "z", "severity": "urgent", "extra": 1}]
    + [{"title": f"t{i}", "episodes": []} for i in range(10)]})
_r = RV.review(_eps, state, model=lambda prompt: "Sure! " + _good)
check("a model answer is used, held to the shape", _r["source"] == "model"
      and _r["issues"][0]["episodes"] == ["a1"] and "extra" not in _r["issues"][0]
      and _r["issues"][0]["severity"] == "medium" and len(_r["issues"]) == RV.MAX_ISSUES, _r)
def _down(prompt):
    raise TimeoutError("card taken")
_r = RV.review(_eps, state, model=_down)
check("a model that does not answer still leaves a review, code only, saying why",
      _r["source"] == "code" and _r["issues"] and "did not answer" in _r.get("note", ""), _r)
_r = RV.review(_eps, state, model=lambda p: "I think things went fine.")
check("and so does one that answers prose", _r["source"] == "code" and "not the JSON" in _r["note"])
check("a quiet day is said, and no model is asked",
      RV.review([_eps[2]], state, model=_down)["issues"] == [])
# The write-up is the reader's Programmer, on Go (CLAUDE.md since 2026-12-05):
# started and polled through the portal as that login.
import io as _io
_calls = []


class _Resp(_io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_urlopen(req, context=None, timeout=None):
    _calls.append((req.get_method(), req.full_url, dict(req.header_items()),
                   json.loads(req.data) if req.data else None))
    if req.full_url.endswith("/improve/api/review"):
        return _Resp(json.dumps({"ok": True, "turn": "rv1"}).encode())
    done = sum(1 for c in _calls if c[1].endswith("/rv1")) >= 2
    return _Resp(json.dumps({"ok": True, "done": done,
                             "text": ("Read the code.\n" + _good) if done else ""}).encode())


_real_urlopen, RV.urllib.request.urlopen = RV.urllib.request.urlopen, _fake_urlopen
_real_poll, RV.POLL_S = RV.POLL_S, 0
try:
    _r = RV.review(_eps, state, model=RV.programmer(21001, "s" * 32, "999000111"))
finally:
    RV.urllib.request.urlopen, RV.POLL_S = _real_urlopen, _real_poll
check("the review is written by a Programmer run, started as the reader",
      _calls[0][0] == "POST" and _calls[0][1].endswith("/improve/api/review")
      and _calls[0][2].get("X-proxy-user") == "999000111", _calls[:1])
check("  told to change nothing and to end with the JSON",
      "change nothing" in _calls[0][3]["prompt"] and _calls[0][3]["prompt"].endswith(RV.build_prompt(_eps, RV.counts_text(state))[-200:]))
check("  polled until it is done, and its answer held to the shape",
      _r["source"] == "model" and len(_r["issues"]) == RV.MAX_ISSUES, _r)
_md = RV.markdown("2026-11-30", RV.review(_eps, state, model=lambda p: _good))
check("nobody named, nobody sent to", RV.recipient({}) == ""
      and RV.recipient({"assistant": {"improve": {"review": {"to": "999000111"}}}}) == "999000111")
_posts = []
def _post(path, body):
    _posts.append((path, body))
    return {"ok": True, "card": ":::goto\nrequest: 7\n:::"} if path.startswith("/improve") else {"ok": True}
_rep = RV.review(_eps, state, model=lambda p: _good)
_n = RV.deliver("2026-11-29", "2026-11-30", _rep, "999000111", _post, Path("/x/2026-11-29.md"))
_reqs = [b for p_, b in _posts if p_ == "/improve/api/requests"]
_msg = [b for p_, b in _posts if p_ == "/chat/agent-event"]
check("each issue is a fix request that starts nothing", _n == len(_rep["issues"]) == len(_reqs)
      and all(b["start"] is False and b["origin"] == "nightly:2026-11-29" for b in _reqs), _reqs[:1])
check("then one message, in a conversation of its own today, with each card",
      len(_msg) == 1 and _msg[0]["chat_id"].startswith("homeweb:999000111:2026-11-30:")
      and _msg[0]["text"].count(":::goto") == len(_reqs), _msg)
check("the prompt asks for the house's language", "in Spanish" in RV.build_prompt(_eps, "", "es"))
check("the report names each issue and its turns", "## 1. Light commands take six rounds" in _md
      and "Turns: a1" in _md, _md)

import shutil  # noqa: E402
shutil.rmtree(tmp, ignore_errors=True)
print("\n%d checks failed" % len(failures) if failures else "\nall checks passed")
raise SystemExit(1 if failures else 0)
