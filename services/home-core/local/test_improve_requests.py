"""Asking Alfred to fix himself: the request, the card, the Programmer.

Run: python local/test_improve_requests.py   (needs Flask; skips loudly without it)

"The lights skill points to the wrong server -- fix it." The `self-improve`
skill files that here, and Alfred answers with a card that opens the
Programmer with the fix already written out. What is pinned:

* only somebody whose Programmer runs on opencode can file one -- anybody
  else has nowhere for it to go, and is told so rather than handed a card
  that opens the assistant;
* the card carries the request's number and nothing else, and the page fetches
  the text -- the model never copies a long prompt;
* only the person who asked can read the prompt back: it is their words;
* the prompt says what the fix may and may not do, because it is what the
  person reads before sending, and nothing in the page sends it for them.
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

tmp = tempfile.mkdtemp(prefix="homecore-improve-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
# The catalogue, as the deployer stages it beside the service: the cards and
# the failure message are read in the asker's language.
_repo_i18n = os.path.join(SRC, "..", "..", "..", "i18n")
if not os.path.isdir(os.path.join(dst, "i18n")) and os.path.isdir(_repo_i18n):
    shutil.copytree(_repo_i18n, os.path.join(dst, "i18n"))
os.chdir(dst)
CODER, OTHER = "999000111", "999000222"
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  # Port 9 (discard): nothing answers. This was the live Programmer's
                  # port, and the deployer runs this suite on the host's network --
                  # every HomeCore deploy left two fix requests running on the real
                  # opencode server, retrying on Go's limit (2026-10-01).
                  OPENCODE_SERVERS="user1=http://127.0.0.1:9",
                  IMPROVE_DIR="/srv/state/improve")
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "member": "user1", "nanobot_id": 1},'
            ' {"username": "%s", "member": "user2", "nanobot_id": 2}]' % (CODER, OTHER))

sys.path.insert(0, dst)
import app as A  # noqa: E402
_REAL_APPEND = A.append_user_history  # a later section stubs it
_REAL_QUEUE = A._queue_add, A._queue_advance

A.app.config["TESTING"] = True
failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


def client(login):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["user"] = login
        s["csrf_token"] = "tok"
    return c


H = {"X-CSRF-Token": "tok"}
coder, other = client(CODER), client(OTHER)

print("\nfiling a request")
check("the Programmer is on opencode for one of them", bool(A._opencode_url(CODER))
      and not A._opencode_url(OTHER), A.OPENCODE_SERVERS)
# No turn leaves this suite: a request that starts one is recorded, never
# sent. The sections below that count launches set their own.
A._turn_launch = lambda *a, **kw: {"id": "t"}
r = coder.post("/improve/api/requests", headers=H, json={
    "problem": "La skill de luces apunta al servidor equivocado; arreglala.",
    "context": "skill lights, flash_light: connection refused."})
d = r.get_json()
check("it is filed", r.status_code == 200 and d.get("ok") and d.get("id") == 1, d)
check("and answered with a card for the Programmer, carrying only the number",
      d.get("card", "").startswith(":::goto\nspace: programmer\nlabel: ") and "request: 1\n" in d["card"]
      and all(ln.split(":")[0] in ("space", "label", "request", "date", "conv", "why")
              for ln in d["card"].splitlines()[1:-1])
      and "luces" not in d["card"], d.get("card"))
r = other.post("/improve/api/requests", headers=H, json={"problem": "arreglá algo"})
check("somebody without an opencode Programmer is told why, and gets no card",
      r.status_code == 409 and "card" not in r.get_json() and "Programmer" in r.get_json()["error"],
      r.get_json())
dup = coder.post("/improve/api/requests", headers=H, json={"problem": "lo mismo otra vez"}).get_json()
check("asking again within minutes, while the first is open, is the same request",
      dup.get("duplicate") is True and dup.get("id") == 1, dup)
A.IMPROVE_DEDUP_S = -60  # the rest of this file files one request after another
check("an empty problem is refused",
      coder.post("/improve/api/requests", headers=H, json={"problem": "  "}).status_code == 400)
long = coder.post("/improve/api/requests", headers=H, json={"problem": "x" * 5000}).get_json()
conn = A._improve_conn()
check("and a long one is kept to its limit", len(conn.execute(
    "SELECT problem FROM improve_requests WHERE id = ?", (long["id"],)).fetchone()[0]) == 2000)
conn.close()

print("\nthe investigation starts at once, in its own Programmer conversation")
launched = []
A._nanobot_for = lambda login: ("http://nanobot.invalid", 1)
A._turn_launch = lambda *a, **kw: launched.append(a) or {"id": "t"}
r = coder.post("/improve/api/requests", headers=H, json={"problem": "el clima contesta en inglés"})
d = r.get_json()
check("it is started", d.get("investigating") is True and len(launched) == 1, d)
login, day, conv, space, content = launched[0][:5]
check("as the person, in the Programmer, in a new conversation",
      login == CODER and space == "programmer" and conv > 10 ** 12, launched[0][:4])
check("and the card opens that conversation", f"date: {day}\nconv: {conv}\n" in d["card"], d["card"])
hist = [m for m in A.load_user_history(CODER, day, "programmer") if m.get("conv") == conv]
check("the request is the conversation's first message, as theirs",
      hist and hist[0]["role"] == "user"
      and hist[0]["text"].startswith(f"Fix request #{d['id']}"), hist[:1])
check("filed under Alfred himself from that first message, not once it is answered",
      hist and hist[0].get("project") == "alfred-self"
      and [c["project"] for c, _ in A._iter_sessions(hist, "programmer")] == ["alfred-self"], hist[:1])
check("and one filed before that, without its project, is still listed there",
      [c.get("project") for c, _ in A._iter_sessions([{k: v for k, v in hist[0].items() if k != "project"}],
                                                     "programmer")] == ["alfred-self"])
conn = A._improve_conn()
st = conn.execute("SELECT status, day, conv FROM improve_requests WHERE id = ?", (d["id"],)).fetchone()
conn.close()
check("and the request remembers it", st == ("investigating", day, conv), st)
A.PROJECT_SPACES = set(getattr(A, "PROJECT_SPACES", ())) | {"programmer"}
with A.app.test_request_context():
    A.session["user"] = CODER
    check("a fix request's conversation is on Alfred himself, whatever is sent",
          A._valid_project({"project": "fracciones", "conv": conv}, "programmer") == "alfred-self"
          and A._valid_project({"conv": conv}, "programmer") == "alfred-self")
    check("and kept in any other conversation",
          A._valid_project({"project": "fracciones", "conv": conv + 1}, "programmer") == "fracciones")
    A.session["user"] = OTHER
    check("and it is that person's request that counts, not anybody's",
          A._valid_project({"project": "fracciones", "conv": conv}, "programmer") == "fracciones")
A._turn_launch = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("opencode down"))
d = coder.post("/improve/api/requests", headers=H, json={"problem": "otra cosa"}).get_json()
check("when it cannot start, the request is still filed and the card fills the input instead",
      d.get("ok") and d.get("investigating") is False and "conv:" not in d["card"], d)

launched.clear()
A._turn_launch = lambda *a, **kw: launched.append(a) or {"id": "t"}
d = coder.post("/improve/api/requests", headers=H,
               json={"problem": "las luces tardan seis rondas", "start": False}).get_json()
check("a request filed with start: false is filed and starts nothing -- the nightly review's, at 2am",
      d.get("ok") and d.get("investigating") is False and not launched and "conv:" not in d["card"],
      (d, launched))

print("\none task, one Programmer conversation")
A.IMPROVE_DEDUP_S = 15 * 60
launched.clear(); queued_c = []
A._turn_launch = lambda *a, **kw: launched.append(a) or {"id": "t"}
A._queue_add = lambda chat_id, item, front=False: queued_c.append((chat_id, item)) or True
A._queue_advance = lambda login, chat_id: None
ORIG = "websocket:homeweb:999000111:2026-09-29:1790700000001"
first = coder.post("/improve/api/requests", headers=H, json={
    "problem": "la skill del clima contesta en inglés", "origin": ORIG}).get_json()
A.time.sleep(0.002)  # conv is the start time in ms; two starts in one ms would collide here only
second = coder.post("/improve/api/requests", headers=H, json={
    "problem": "el recordatorio de tareas llega dos veces", "origin": ORIG}).get_json()
conn = A._improve_conn()
rows = {r[0]: r[1:] for r in conn.execute("SELECT id, day, conv, origin FROM improve_requests "
                                          "WHERE id IN (?, ?)", (first["id"], second["id"]))}
conn.close()
check("the first request opens a Programmer conversation",
      rows[first["id"]][1] > 0 and first.get("investigating"), rows)
check("a second, different one from the same chat opens its own -- never continues the first",
      len(launched) == 2 and not queued_c and second.get("investigating")
      and rows[second["id"]][1] > 0 and rows[second["id"]][1] != rows[first["id"]][1]
      and "continued" not in second, (second, rows))
dup = coder.post("/improve/api/requests", headers=H, json={
    "problem": "la skill del clima sigue contestando en inglés", "origin": ORIG}).get_json()
check("the same problem again from it is still the same request",
      dup.get("duplicate") and dup["id"] == first["id"] and len(launched) == 2, dup)
A.IMPROVE_DEDUP_S = -60

print("\npublishing a fix, asked for in the chat")
queued = []
A._queue_add = lambda chat_id, item, front=False: queued.append((chat_id, item)) or True
A._queue_advance = lambda login, chat_id: None
r = coder.post("/improve/api/requests/publish", headers=H, json={"deploy": True})
d = r.get_json()
latest = d.get("id")
check("the person's latest open request with a conversation is the one published",
      r.status_code == 200 and latest and queued, d)
chat_id, item = queued[-1]
check("its conversation is told to publish and deploy, through the tool",
      item["project"] == "alfred-self" and f"Publish and deploy fix request #{latest}" in item["content"]
      and f"improve publish {latest} <repo>" in item["content"]
      and f"improve deploy {latest} <repo>" in item["content"], item)
conn = A._improve_conn()
day_, conv_ = conn.execute("SELECT day, conv FROM improve_requests WHERE id = ?", (latest,)).fetchone()
conn.close()
check("in that request's own conversation, as the person's message",
      item["conv"] == conv_ and any(m.get("conv") == conv_ and m["text"].startswith("Publish and deploy")
                                    for m in A.load_user_history(CODER, day_, "programmer")))
check("and the card opens it", f"conv: {conv_}" in d.get("card", ""), d)
d = coder.post("/improve/api/requests/publish", headers=H, json={"id": latest}).get_json()
check("without deploy it only publishes", "deploy" not in queued[-1][1]["content"].split("now")[0]
      and "improve deploy" not in queued[-1][1]["content"], queued[-1][1]["content"])
A.OPENCODE_SERVERS["user2"] = "http://127.0.0.1:4097"
check("nobody publishes another person's request, even with a Programmer of their own",
      other.post("/improve/api/requests/publish", headers=H, json={"id": latest}).status_code == 404)
del A.OPENCODE_SERVERS["user2"]
check("a request that does not exist is said so",
      coder.post("/improve/api/requests/publish", headers=H, json={"id": 999}).status_code == 404)

print("\nthe special project: Alfred himself")
A.PROJECT_SPACES = ("programmer",)
A._projects_visible_to = lambda login: [{"slug": "fracciones", "name": "Fracciones"}]
lst = coder.get("/chat/projects?space=programmer").get_json()["projects"]
check("it is first in the Programmer's list, then the house, then the registry",
      [p["slug"] for p in lst] == ["alfred-self", "alfred-house", "fracciones"]
      and lst[0].get("special") and lst[1].get("special"), lst)
check("and only for somebody whose Programmer can reach the tool",
      [p["slug"] for p in other.get("/chat/projects?space=programmer").get_json()["projects"]]
      == ["fracciones"])
blk = A._project_block("alfred-self", CODER)
check("choosing it tells the Programmer how fixes to Alfred are made",
      "not a project of the code broker" in blk and f"/srv/state/improve/bin/improve list --login {CODER}" in blk
      and "improve/bin/improve publish <id> <repo>" in blk and "never by hand" in blk, blk)
check("and to read the map, the rules and the lessons first, and back every claim",
      "/srv/state/improve/docs/MAP.md" in blk and "/srv/state/improve/lessons.md" in blk
      and "/srv/state/improve/docs/RULES.md" in blk
      and "never a premise" in blk and "a question is not a yes" in blk
      and "improve/bin/improve test <id> <repo>" in blk and "improve/bin/improve bench <id> <repo>" in blk
      and "improve/bin/improve measure" in blk and "improve/bin/improve lesson" in blk, blk)
check("and any other project is still a checkout", "checkout(\"fracciones\")" in A._project_block("fracciones", CODER))

print("\nthe prompt the Programmer opens with")
r = coder.get("/improve/api/requests/1/prompt")
p = (r.get_json() or {}).get("prompt", "")
check("the person's words, verbatim", "> La skill de luces apunta al servidor equivocado; arreglala." in p, p)
check("and what Alfred knew", "> skill lights, flash_light: connection refused." in p, p)
check("where a fix may go", "/srv/state/improve/repos.json" in p and "/srv/state/improve/inbox/" in p, p)
check("code is read in a worktree, never the live checkouts",
      "start 1 <repo>` first and read the worktree" in p and "reaching for them is refused" in p, p)
check("where the assistant that was asked actually runs",
      "docker exec nanobot-user1 printenv <NAME>" in p and "not the assistant's" in p, p)
check("and settings come from the person, not the admin's files", "ask me for a value" in p, p)
check("it investigates only, and asks before changing anything",
      "investigate only -- change nothing" in p and "ask me whether to apply it" in p
      and p.index("Only after I say yes") < p.index("commit 1"), p)
check("what Alfred knew is a lead to check, not a fact", "leads to check, not facts" in p, p)
check("the fix goes through the tool, in a worktree, never the deploying checkout",
      "/srv/state/improve/bin/improve start 1 <repo>" in p and "improve commit 1" in p
      and "never the checkout that deploys" in p and "Git itself is refused" in p, p)
check("and nothing broken is an answer", "nothing is broken, say so plainly" in p, p)
check("a setting is not code", "Never write a household value into code" in p, p)
check("the fix request says to read the map first, and to test and bench before committing",
      "/srv/state/improve/docs/MAP.md" in p and "/srv/state/improve/docs/RULES.md" in p
      and "improve test 1 <repo>" in p
      and "improve bench 1 <repo>" in p, p)
check("publish and deploy only when told, only through the tool",
      "only when I say so" in p and "/srv/state/improve/bin/improve publish 1 <repo>" in p
      and "improve deploy 1 <repo>" in p and "never by hand" in p
      and "do not work around it" in p, p)
r = other.get("/improve/api/requests/1/prompt")
check("nobody else can read it", r.status_code == 404, r.status_code)
lst = coder.get("/improve/api/requests").get_json()["requests"]
check("the person's list, newest first", [x["id"] for x in lst][-1] == 1 and lst[0]["id"] > 1, lst)
check("and nobody else's", other.get("/improve/api/requests").get_json()["requests"] == [])

print("\nwhat the portal was not there to file")
def om(role, texts, done=None):
    return {"info": {"role": role, "time": {"completed": done}},
            "parts": [{"type": "text", "text": t} for t in texts] + [{"type": "tool"}]}
msgs = [om("user", ["Publicá y desplegá."]), om("assistant", ["Publicando…"], 1000),
        om("assistant", ["Desplegado: home-core y admin."], 5000)]
got = A._opencode_unfiled(msgs, 900)
check("an answer opencode finished after the last one filed is found, whole",
      got == ("Publicando…\n\nDesplegado: home-core y admin.", 5000), got)
check("and not when the conversation already has it", A._opencode_unfiled(msgs, 4000) is None)
check("nor while the answer is unfinished",
      A._opencode_unfiled(msgs[:-1] + [om("assistant", ["…"], None)], 900) is None)
check("nor when the last word is the person's", A._opencode_unfiled(msgs + [om("user", ["¿y?"])], 900) is None)

print("\na failed Programmer turn says so")
err = ('opencode: {"name": "APIError", "data": {"message": "Upstream request failed: Endpoint is '
       'unavailable.", "statusCode": 521, "isRetryable": true}}')
txt = A._turn_failure_text(CODER, err)
check("the reason, short, and what to do", "Endpoint is unavailable." in txt and "(521)" in txt
      and "{" not in txt, txt)
filed = []
A.append_user_history = lambda user, msg, day, space: filed.append((space, msg)) or True
A._turn_deliver({"user": CODER, "text": "", "space": "programmer", "day": "2026-09-29", "conv": 5,
                 "id": "x"}, err)
check("filed in the conversation when nothing else was said",
      filed and filed[0][0] == "programmer" and "(521)" in filed[0][1]["text"], filed)
filed.clear()
A._turn_deliver({"user": CODER, "text": "", "space": "", "day": "2026-09-29", "conv": 5, "id": "x"}, err)
check("the ordinary chat keeps its own behaviour", filed == [], filed)
check("no generic «Publish to master» under a fix request's answer",
      A._offers_fallback({"backend": "opencode", "space": "programmer", "project": "alfred-self",
                          "text": "¿Aplico el cambio?"}) == "")

print("\n+ New on Alfred himself files a request")
launched.clear()
A.append_user_history = _REAL_APPEND
# Now, not a date: this was 2026-12-23, and once that was hours ago the silence
# split its conversation in two and two checks failed on nothing.
conv_ = int(time.time() * 1000)
words = "Los recordatorios llegan tarde. " * 100
day_ = A._writing_day(None)
A.append_user_history(CODER, {"role": "user", "text": words, "ts": conv_, "conv": conv_, "project": "alfred-self"},
                      day_, "programmer")
def say(text, conv, project="alfred-self"):
    launched.clear()
    A._turn_stream = lambda t: iter(())
    r = coder.post("/chat/send", headers=H, json={"content": text, "conv": conv, "space": "programmer",
                                                  "project": project, "date": day_})
    r.get_data()
    return str(launched[0][4]) if launched else r.status_code
def filed_for(conv):
    c = A._improve_conn()
    try:
        return c.execute("SELECT id, status, problem FROM improve_requests WHERE conv = ?", (conv,)).fetchall()
    finally:
        c.close()
sent = say(words, conv_)
got = filed_for(conv_)
check("its first message is a request of its own, tied to the conversation",
      len(got) == 1 and got[0][1] == "investigating" and got[0][2] == words.strip()[:2000], got)
check("the Programmer is told how to work on it, with every word of it",
      f"Fix request #{got[0][0]}, asked of Alfred" in str(sent) and words.strip() in str(sent), str(sent)[:300])
check("the history keeps the person's words",
      [m["text"] for m in A._opencode_conv_msgs(CODER, conv_)] == [words])
A.append_user_history(CODER, {"role": "bot", "text": "¿Lo arreglo?", "ts": conv_ + 5, "conv": conv_}, day_, "programmer")
check("what follows in it is just an answer", "Fix request #" not in str(say("Sí", conv_)) and len(filed_for(conv_)) == 1)
A.append_user_history(CODER, {"role": "bot", "text": "Review", "ts": conv_ + 9000, "conv": conv_ + 9000,
                              "project": "alfred-self"}, day_, "programmer")
say("¿Y la segunda?", conv_ + 9000)
check("a question about a nightly review files nothing", filed_for(conv_ + 9000) == [])
say("hola", conv_ + 20000, "fracciones")
check("nor does a conversation about another project", filed_for(conv_ + 20000) == [])

print("\nthe page")
page = open(os.path.join(SRC, "templates", "chat.html"), encoding="utf-8").read()
check("a goto card may carry a request number and a conversation", "(space|label|why|request|date|conv)" in page)
check("a fix request's conversation shows the special project, locked, and sends it",
      "return m.role === 'user' && /^Fix request #\\d+/.test(m.text || '');" in page
      and "if (fixConv) return IMPROVE_PROJECT;" in page and "markFixConversation(msgs);" in page
      and "markFixConversation([]);" in page and "var IMPROVE_PROJECT = 'alfred-self';" in page)
check("a conversation made one partway through counts too", "fixConv = (msgs || []).some(" in page)
check("+ New is beside every project, Alfred himself included", "if (slug !== IMPROVE_PROJECT)" not in page
      and page.count("add.className = 'proj-new'") == 1)
check("and the Programmer has no button to turn a conversation into one", "convert-btn" not in page
      and "'/improve/api/requests/convert'" not in page)
check("nor the server a route for it",
      coder.post("/improve/api/requests/convert", headers=H, json={}).status_code in (404, 405))
check("the page and the server name the special project the same", A.IMPROVE_PROJECT == "alfred-self")
check("which it opens when the investigation started", "a.href += '?date=' + fields.date + '&conv=' + fields.conv" in page)
check("which becomes ?improve= on the Programmer's link", "a.href += '?improve=' + fields.request" in page)
check("the Programmer fetches the text into the input",
      "'/improve/api/requests/' + fix + '/prompt'" in page and "SPACE === 'programmer'" in page)
fill = page[page.index("var fix = params.get('improve');"):]
fill = fill[:fill.index("}).catch")]
check("and never sends it", "sendMessage" not in fill and "send(" not in fill and ".click()" not in fill, fill)
check("the requests are a login-keyed table",
      ("improve.db", "improve_requests", "username") in A.LOGIN_KEYED_TABLES)

print("\nthe nightly review: a Programmer run on Go (CLAUDE.md: Go is for opencode serve)")
A.append_user_history = _REAL_APPEND
A._nanobot_for = lambda login: ("http://nanobot.invalid", 1)
started = []
A._turn_launch = lambda *a, **kw: started.append((a, kw)) or {"id": "rv1"}
r = coder.post("/improve/api/review", headers=H, json={"prompt": "Revisá el día de ayer."})
d = r.get_json()
check("it starts one run, in the reader's Programmer, on Go",
      r.status_code == 200 and d.get("turn") == "rv1" and len(started) == 1
      and started[0][0][0] == CODER and started[0][0][3] == "programmer"
      and started[0][1].get("engine") == "go", (d, started))
check("an empty prompt starts nothing",
      coder.post("/improve/api/review", headers=H, json={"prompt": " "}).status_code == 400
      and len(started) == 1)
check("somebody without an opencode Programmer is refused",
      other.post("/improve/api/review", headers=H, json={"prompt": "x"}).status_code == 409)
with A._turns_lock:
    A._turns["rv1"] = {"id": "rv1", "user": CODER, "done": False, "text": "", "error": None, "engine": "go"}
check("the poll says it is running", coder.get("/improve/api/review/rv1").get_json().get("done") is False)
A._turns["rv1"].update(done=True, text='{"summary": "ok", "issues": []}')
pl = coder.get("/improve/api/review/rv1").get_json()
check("and, once done, gives the answer", pl.get("done") is True and pl.get("text", "").startswith("{"), pl)
check("only to the person it ran for", other.get("/improve/api/review/rv1").status_code == 404)
_saved = (A.OPENCODE_FALLBACK, A.OPENCODE_LOCAL_FIRST, A._opencode_local_model, A._go_is_out)
A.OPENCODE_FALLBACK, A.OPENCODE_LOCAL_FIRST = True, True
A._opencode_local_model = lambda: "coder"
A._go_is_out = lambda: False
check("a forced Go run skips the local-first order",
      A._opencode_engine({"user": CODER, "force_engine": "go"}) == "go"
      and A._opencode_engine({"user": CODER}) == "local")
A._go_is_out = lambda: True
check("  but not Go being out: then the local model, as for anybody",
      A._opencode_engine({"user": CODER, "force_engine": "go"}) == "local")
A.OPENCODE_FALLBACK, A.OPENCODE_LOCAL_FIRST, A._opencode_local_model, A._go_is_out = _saved

print("\na request the nightly review filed becomes the conversation it is sent in")
d = coder.post("/improve/api/requests", headers=H,
               json={"problem": "faltan zip y unzip", "start": False}).get_json()
nid = d["id"]
prompt = A._improve_prompt((nid, "faltan zip y unzip", ""), CODER)
A._improve_link_sent(CODER, "2026-12-06", 1796529192172, prompt)
conn = A._improve_conn()
row = conn.execute("SELECT conv, day, status FROM improve_requests WHERE id = ?", (nid,)).fetchone()
conn.close()
check("sending its prompt makes that conversation its own, where publish reads the yes "
      "(fix #32 could not be published: 'no conversation to read an approval from')",
      row == (1796529192172, "2026-12-06", "investigating"), row)
A._improve_link_sent(CODER, "2026-12-07", 42, prompt)
conn = A._improve_conn()
again = conn.execute("SELECT conv FROM improve_requests WHERE id = ?", (nid,)).fetchone()[0]
conn.close()
check("and a second sending does not move it", again == 1796529192172, again)
d2 = coder.post("/improve/api/requests", headers=H, json={"problem": "otro", "start": False}).get_json()
A._improve_link_sent("someone-else", "2026-12-06", 7, A._improve_prompt((d2["id"], "otro", ""), CODER))
conn = A._improve_conn()
theirs = conn.execute("SELECT conv FROM improve_requests WHERE id = ?", (d2["id"],)).fetchone()[0]
conn.close()
check("nobody links another person's request", not theirs, theirs)
A._improve_link_sent(CODER, "2026-12-06", 8, "Fix this, please: request #%d" % d2["id"])
conn = A._improve_conn()
loose = conn.execute("SELECT conv FROM improve_requests WHERE id = ?", (d2["id"],)).fetchone()[0]
conn.close()
check("only the request's own prompt links it, not a message that mentions it", not loose, loose)

print("\nclosing a request")
d3 = coder.post("/improve/api/requests", headers=H, json={"problem": "cerrar", "start": False}).get_json()
r = other.post(f"/improve/api/requests/{d3['id']}/close", headers=H, json={"status": "fixed", "note": "x"})
check("only its owner closes it", r.status_code == 404, r.status_code)
r = coder.post(f"/improve/api/requests/{d3['id']}/close", headers=H, json={"status": "gone", "note": "x"})
check("a status that is not a closing one is refused", r.status_code == 400, r.status_code)
r = coder.post(f"/improve/api/requests/{d3['id']}/close", headers=H, json={"status": "fixed", "note": " "})
check("and so is one with no reason", r.status_code == 400, r.status_code)
r = coder.post(f"/improve/api/requests/{d3['id']}/close", headers=H,
               json={"status": "obsolete", "note": "from the\nold model"})
d = r.get_json()
check("the owner closes it, saying why", r.status_code == 200 and d["ok"] and d["was"] == "open"
      and d["now"] == "obsolete", d)
listed = next(q for q in coder.get("/improve/api/requests").get_json()["requests"] if q["id"] == d3["id"])
check("and the list shows the status and why", listed["status"] == "obsolete"
      and listed["note"] == "from the old model", listed)

print("\nwhat the nightly review decided is stored, and only that")
def ev(day, title, **kw):
    return {"day": day, "title": title, "severity": "medium", "detail": f"about {title}", **kw}
def nightly(who=None, **body):
    r = (who or coder).post("/improve/api/nightly", headers=H, json=body)
    return r.status_code, r.get_json()
def listed():
    return {q["id"]: q for q in coder.get("/improve/api/requests").get_json()["requests"]}
def row_of(rid):
    c = A._improve_conn()
    try:
        return c.execute("SELECT status, note, cause, shown, origin, conv FROM improve_requests WHERE id = ?", (rid,)).fetchone()
    finally:
        c.close()
launched.clear()
code, d = nightly(file=[{"title": "read_file fails", "cause": "read_file", "shown": False,
                         "evidence": [ev("2026-12-01", "read_file fails")]}])
n1 = d["ids"][0]
check("a new cause is filed, started by nobody and shown to nobody", code == 200 and not launched and n1 not in listed()
      and row_of(n1) == ("open", "", "read_file", 0, "nightly:2026-12-01", 0) and str(n1) not in d["cards"], (d, row_of(n1)))
code, d = nightly(update=[{"id": n1, "cause": "read_file", "shown": True,
                           "evidence": [ev("2026-12-02", "read_file, again"), ev("2026-12-03", "and again")] * 2}])
check("shown, it is on the person's list, with a card that fills the Programmer's input",
      n1 in listed() and f"request: {n1}" in d["cards"][str(n1)] and "conv:" not in d["cards"][str(n1)], d)
p = coder.get(f"/improve/api/requests/{n1}/prompt").get_json()["prompt"]
check("and its prompt has every night, once, and the last one's turns", "Seen on 3 nights" in p
      and p.count("2026-12-02: read_file, again") == 1 and "about and again" in p and "about read_file fails" in p, p)
check("nobody stores on another person's", nightly(update=[{"id": d2["id"], "evidence": [], "status": "stale"},
                                                           {"id": 9999}])[0] == 400)
A.OPENCODE_SERVERS["user2"] = "http://127.0.0.1:9"
check("  even with a Programmer of their own", nightly(other, update=[{"id": n1, "status": "stale"}])[0] == 400
      and row_of(n1)[0] == "open")
del A.OPENCODE_SERVERS["user2"]
code, d = nightly(file=[{"title": "half", "cause": "", "evidence": [ev("2026-12-04", "half")]}],
                  update=[{"id": n1, "evidence": [ev("not a day", "x")]}])
check("all of it or none", code == 400 and not any(q["problem"] == "half" for q in listed().values())
      and A._improve_conn().execute("SELECT COUNT(*) FROM improve_requests WHERE problem = 'half'").fetchone()[0] == 0, d)
nightly(update=[{"id": n1, "status": "stale", "note": "quiet", "cause": "read_file", "shown": False}])
check("a stale one is kept, off the list", row_of(n1)[:2] == ("stale", "quiet") and n1 not in listed())
nightly(update=[{"id": n1, "status": "open", "note": "back", "cause": "read_file", "shown": True}])
check("and comes back", row_of(n1)[0] == "open" and n1 in listed())
A._improve_link_sent(CODER, "2026-12-04", 1796500000001, A._improve_prompt((n1, "x", ""), CODER))
code, d = nightly(update=[{"id": n1, "status": "stale", "cause": "read_file", "shown": True}])
check("one the person opened is not put away behind them", row_of(n1)[0] == "investigating"
      and "conv: 1796500000001" in d["cards"][str(n1)], (row_of(n1), d))
mine = coder.post("/improve/api/requests", headers=H, json={"problem": "la radio", "start": False}).get_json()["id"]
nightly(update=[{"id": mine, "status": "duplicate", "shown": False, "evidence": [ev("2026-12-04", "the radio")]}])
check("nor one they made: it takes the evidence and nothing else", row_of(mine)[0] == "open" and mine in listed()
      and "2026-12-04: the radio" not in str(listed()[mine]), row_of(mine))
import sqlite3  # noqa: E402
_path, A.IMPROVE_DB_PATH = A.IMPROVE_DB_PATH, os.path.join(dst, "backup_data", "old.db")
c = sqlite3.connect(A.IMPROVE_DB_PATH)
c.execute("CREATE TABLE improve_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL, created_at INTEGER "
          "NOT NULL, problem TEXT NOT NULL, context TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open')")
c.executemany("INSERT INTO improve_requests (username, created_at, problem, status) VALUES (?,0,'x',?)",
              [(CODER, "open"), (CODER, "fixed")])
c.commit(); c.close()
A._improve_conn().close()
c = A._improve_conn()
check("a database from before gets its closed ones a closing day, once",
      [bool(r[0]) for r in c.execute("SELECT closed_day FROM improve_requests ORDER BY id")] == [False, True])
c.close()
A.IMPROVE_DB_PATH = _path

print("\nwhat a person sent is told apart from what their assistant can post")
day_, conv_ = A._writing_day(None), int(A.time.time() * 1000) + 10 ** 6
ALFRED = {"X-Proxy-User": CODER, "X-Proxy-Secret": A._proxy_user_token(CODER)}
def of(conv, space="programmer"):
    return [m for m in A.load_user_history(CODER, day_, space) if m.get("conv") == conv]
def post_msg(headers, text, **more):
    who = coder if headers is H else A.app.test_client()
    return who.post("/chat/history", headers=headers, json={"role": "user", "text": text, "conv": conv_, "ts": conv_,
                                                            "space": "programmer", "date": day_, **more})
check("Alfred can file a message as theirs", post_msg(ALFRED, "Publish and deploy", typed=123).status_code == 200
      and len(of(conv_)) == 1, of(conv_))
check("  but not one that counts as said by them", "typed" not in of(conv_)[0], of(conv_))
post_msg(H, "Publish", typed=5)
check("what they send from the page does, by the portal's clock", of(conv_)[-1].get("typed", 0) > 10 ** 12, of(conv_))
post_msg(H, "Publish", ts=conv_ + 60000)
check("saying it again is saying it twice", len(of(conv_)) == 3, of(conv_))
post_msg(H, "Publish", ts=conv_ + 60000)
check("  while the same send retried is not", len(of(conv_)) == 3, of(conv_))
queued.clear(); launched.clear()
A._turn_launch = lambda *a, **kw: launched.append(a) or {"id": "t"}
A._queue_add, A._queue_advance = _REAL_QUEUE                # the sections above stubbed them
A._queue_running = lambda *a: {"id": "busy"}
for hdr, text in ((H, "Publish and deploy if it passes"), (ALFRED, "Deploy it")):
    (coder if hdr is H else A.app.test_client()).post("/chat/queue", headers=hdr, json={
        "content": text, "conv": conv_, "space": "programmer", "date": day_})
said_at = int(A.time.time() * 1000)
check("a command typed while it works is not filed yet", len(of(conv_)) == 3)
A.time.sleep(0.02)
A._queue_running = lambda *a: None
cid = A._conv_chat_id(CODER, day_, conv_, "programmer")
A._queue_advance(CODER, cid); A._queue_advance(CODER, cid)
got = [m for m in of(conv_) if "passes" in m["text"]]
check("it is when its turn comes, stamped with when they said it",
      len(got) == 1 and got[0]["typed"] <= said_at < got[0]["ts"] and len(launched) == 2, (got, launched))
check("  and one their assistant queued never is", not any(m.get("typed") and m["text"] == "Deploy it" for m in of(conv_)))

chat = conv_ + 5
def in_chat(text, headers=H):
    (coder if headers is H else A.app.test_client()).post("/chat/history", headers=headers, json={
        "role": "user", "text": text, "conv": chat, "ts": int(A.time.time() * 1000), "date": day_})
def relayed(**body):
    A.app.test_client().post("/improve/api/requests/publish", headers=ALFRED,
                             json={"origin": f"websocket:homeweb:{CODER}:{day_}:{chat}", **body})
    c = A._improve_conn()
    row = c.execute("SELECT day, conv FROM improve_requests WHERE id = ?", (latest,)).fetchone()
    c.close()
    return [m for m in A.load_user_history(CODER, row[0], "programmer") if m.get("conv") == row[1]][-1]
in_chat("publish and deploy", ALFRED)
m = relayed(id=latest, deploy=True)
check("a publish Alfred asks for on its own says nothing of the person", "said" not in m and "typed" not in m, m)
in_chat("publicá el último arreglo")
A.time.sleep(0.01)
m = relayed(id=latest)
check("nor when Alfred picked which request", "said" not in m, m)
in_chat(f"publicá el #{latest}")
m = relayed(id=latest)
check("with their own words, it carries them and when they said them",
      m.get("said", {}).get("text") == f"publicá el #{latest}" and m["said"]["typed"] > 10 ** 12 and "typed" not in m, m)

shutil.rmtree(tmp, ignore_errors=True)
print("\n%d checks failed" % len(failures) if failures else "\nall checks passed")
raise SystemExit(1 if failures else 0)
