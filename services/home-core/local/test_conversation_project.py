"""A Programmer conversation remembers its project on the server.

Run: python local/test_conversation_project.py   (needs Flask; skips without it)

The project selector used to be one localStorage value per browser. Open the
same conversation from a laptop after starting it on a phone and the laptop's
last choice was selected -- the next message pointed the Programmer at a
different checkout from the one the conversation was about, and nothing said
so. The project is now filed with the conversation's messages, and the page
asks before a switch in the middle of one.

Both halves are pinned here: the server stamps (from the page's POST, from the
turn that files the reply, and onto a duplicate the page got to first), and the
page restores from the stamp and confirms a switch.
"""
import os
import re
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

tmp = tempfile.mkdtemp(prefix="homecore-convproject-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32,
                  DEBUG_API_KEY="d" * 32)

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


DAY = "2026-08-01"
T0 = 1785700000000
SPACE = "programmer"

A.app.config["TESTING"] = True
client = A.app.test_client()
with client.session_transaction() as s:
    s["user"] = USER
    s["csrf_token"] = "tok"


def post(**body):
    body.setdefault("date", DAY)
    return client.post("/chat/history", json=body, headers={"X-CSRF-Token": "tok"})


def stored():
    return A.load_user_history(USER, DAY, SPACE)


print("the page's message carries its project into history")
r = post(role="user", text="arreglá el login", ts=T0, conv=T0, space=SPACE, project="web-app")
check("accepted", r.status_code == 200, r.status_code)
check("filed with the project", stored()[-1].get("project") == "web-app", stored()[-1])

# A conversation of its own: in T0 the conversation's project now wins anyway.
post(role="user", text="y el registro", ts=T0 + 1000, conv=T0 + 1000, space=SPACE,
     project="../../etc")
check("a value that is not a slug is not filed", "project" not in stored()[-1], stored()[-1])

post(role="user", text="qué hay de cena", ts=T0, conv=T0, project="web-app")
check("outside a project space nothing is filed",
      "project" not in A.load_user_history(USER, DAY)[-1], A.load_user_history(USER, DAY))

print("\nthe turn files the reply with the project it ran on")
turn = A._turn_new(USER, "homeweb:x", DAY, T0, SPACE, project="web-app")
turn["text"] = "Listo, el login anda."
A._turn_deliver(turn)
check("the reply carries it", stored()[-1].get("project") == "web-app", stored()[-1])

# The page often files the same reply first, with no project; the server's
# copy is a duplicate then, and its project must not go with it.
# Now, not T0: the dedup window is about wall-clock time, and the turn files with time.time().
# In a conversation of its own, not yet stamped: in T0 the page's copy would
# already be filed under T0's project.
TD = T0 + 2000
post(role="bot", text="Ahora el registro también.", ts=int(time.time() * 1000), conv=TD,
     space=SPACE)
turn = A._turn_new(USER, "homeweb:x", DAY, TD, SPACE, project="api")
turn["text"] = "Ahora el registro también."
A._turn_deliver(turn)
last = stored()[-1]
check("a duplicate's project lands on the page's copy",
      last.get("text") == "Ahora el registro también." and last.get("project") == "api"
      and last.get("conv") == TD, last)
check("and it was not filed twice",
      sum(m.get("text") == "Ahora el registro también." for m in stored()) == 1)

other = A._turn_new(USER, "homeweb:y", DAY, T0, "designer", project="web-app")
other["text"] = "un afiche"
A._turn_deliver(other)
check("a space with no selector files no project",
      "project" not in A.load_user_history(USER, DAY, "designer")[-1])

print("\na conversation belongs to one project for good")
T1 = T0 + 600000
post(role="user", text="empecemos con la api", ts=T1, conv=T1, space=SPACE, project="api")
post(role="user", text="ahora el front", ts=T1 + 1000, conv=T1, space=SPACE, project="web-app")
check("a later message naming another project is filed under the conversation's",
      stored()[-1].get("project") == "api", stored()[-1])
with A.app.test_request_context():
    A.session["user"] = USER
    check("  for a started conversation", A._valid_project(
        {"conv": T1, "project": "web-app"}, SPACE) == "api")
    check("  and a new conversation takes the one it is started with", A._valid_project(
        {"conv": T1 + 999999, "project": "web-app"}, SPACE) == "web-app")

print("\nthe history lists each conversation's project")
with A.app.test_request_context(f"/chat/sessions?space={SPACE}"):
    A.session["user"] = USER
    out = A.chat_sessions().get_json()["sessions"]
by_start = {s["start"]: s for s in out}
check("the conversation started on api is listed under api",
      by_start.get(T1, {}).get("project") == "api", by_start.get(T1))
check("and the first one under web-app", by_start.get(T0, {}).get("project") == "web-app",
      by_start.get(T0))

print("\nAlfred's work on the house is a project with no checkout")
blk = A._project_block(A.HOUSE_PROJECT, USER)
check("it is told to stay out of repositories",
      "Do not `checkout`" in blk and "fix request" in blk, blk)
check("its slug is a valid project", A._valid_project(
    {"conv": T0 + 7777777, "project": A.HOUSE_PROJECT}, SPACE) == A.HOUSE_PROJECT)
check("it offers no publish or merge",
      "turn.get('project') in (IMPROVE_PROJECT, HOUSE_PROJECT)" in
      open(os.path.join(SRC, "app.py"), encoding="utf-8").read())

print("\nthe page: grouped by project, no switching, + New per project")
src = open(os.path.join(SRC, "templates", "chat.html"), encoding="utf-8").read()
check("a message carries its project, and the server files it with it",
      "if (proj) body.project = proj;" in src
      and "entry[key] = item[key]" in open(os.path.join(SRC, "app.py"), encoding="utf-8").read())
check("painting a conversation restores its project",
      re.search(r"function markFixConversation[\s\S]*?applyConversationProject\(msgs\);\n  \}",
                src) is not None)
check("the first stamp is the conversation's, as on the server",
      re.search(r"for \(var i = 0; i < \(msgs \|\| \[\]\)\.length; i\+\+\)", src) is not None)
check("there is no project selector to switch with",
      'id="project-sel"' not in src and "projectSel" not in src
      and "project_switch_confirm" not in src)
check("the header names the conversation's project", 'id="project-label"' in src)
check("a project shows its last conversation and archives the rest, folded and still there",
      "if (list.length) items.appendChild(sessionItem(list[0]));" in src and "list.slice(1)" in src
      and "addConversations(items, slug, groups[slug]);" in src and "addConversations(box.lastChild, '', loose);" in src)
check("the sidebar groups by project", "function paintProjectGroups" in src
      and "if (HAS_PROJECTS) { paintProjectGroups(sessions); return; }" in src)
check("each project heading starts its own conversations", "startNewChat(slug);" in src)
check("a heading folds its conversations, folded by default",
      "box.classList.toggle('folded')" in src
      and "if (!open) box.classList.add('folded');" in src
      and ".proj-group.folded .proj-items { display: none; }" in src)
check("+ New does not fold the heading it sits on", "e.stopPropagation();" in src)
check("the heading of the conversation on screen opens by itself",
      "|| (here && foldedHere !== hereKey)" in src
      and "groups[slug].some(function(s) { return s.id === curSessionId; })" in src)
check("the space-wide + New is hidden where conversations have projects",
      '<button id="new-chat-btn"{% if has_projects %} hidden{% endif %}>' in src)
groups = src[src.index("function paintProjectGroups"):]
check("the project last talked about comes first, the untouched ones after",
      0 < groups.index("if (s.project) group(s.project).push(s);") < groups.index("projectList.forEach(function(p) { group(p.slug); });"))
check("a conversation with no project cannot be started",
      "if (needsProject() && (" in src)
check("nothing remembers a project for the next conversation",
      "getItem('programador-project')" not in src)
CATALOGUE = next(p for p in (os.path.join(SRC, "i18n", "en.json"),
                             os.path.join(SRC, "..", "..", "..", "i18n", "en.json"))
                 if os.path.exists(p))
for key in ("chat.house_project_name", "chat.project_none", "chat.project_new_hint", "chat.project_no_conversations",
            "chat.project_registry_empty", "chat.project_pick_first"):
    check(f"{key} is in en.json",
          f'"{key}"' in open(CATALOGUE, encoding="utf-8").read())

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
