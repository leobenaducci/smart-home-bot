"""A finished job in the Programmer ends with buttons, and the model is told so last.

Run: python local/test_offers_block.py   (needs Flask; skips loudly without it)

The agent file said "end with an `:::ask` block". The standing context, which
is what the model reads *last* on every turn, carried the ask rules -- "only if
it changes what you deliver", "asking is for when being wrong costs redoing the
work" -- and a model reads those, correctly, as "no buttons on an offer". So a
finished change ended in «queda en la rama esperando merge» with nothing to
tap, and "also offer continue working" never happened.

The fix is a block of its own placed *after* the ask rules, so it wins. That
order is the whole point and is what this pins: present in the Programmer,
after the ask block, and absent from a profession that has no project.
"""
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

tmp = tempfile.mkdtemp(prefix="homecore-offers-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32,
                  DEBUG_API_KEY="d" * 32)
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(name, ok, why=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else "  -- " + why))
    if not ok:
        failures.append(name)


with A.app.test_request_context("/"):
    prog = A._compose_turn_content("user1", "hola", [], [], "programmer",
                                   project="fracciones")
    other = A._compose_turn_content("user1", "hola", [], [], "teacher")

text = prog if isinstance(prog, str) else "".join(
    p.get("text", "") for p in prog if isinstance(p, dict))
other_text = other if isinstance(other, str) else "".join(
    p.get("text", "") for p in other if isinstance(p, dict))

ask_at = text.find("[Asking without making anybody type]")
offers_at = text.find("[When a piece of work lands]")

check("the Programmer's turn carries the ask rules", ask_at >= 0)
check("and the offers block", offers_at >= 0,
      "a finished job goes back to ending in prose")
check("with the offers block AFTER the ask rules",
      ask_at >= 0 and offers_at > ask_at,
      "placed first it loses to the rule that says not to ask")
check("the block names the carry-on option",
      "Keep working" in text,
      "the one option every offer must have")
check("and says the ask rule does not apply to finishing",
      "exception to rule 1" in text,
      "without that the two blocks simply contradict each other")
check("a profession with no project gets no offers block",
      "[When a piece of work lands]" not in other_text,
      "the Teacher does not commit, push or deploy anything")
A.PROGRAMMER_CODERS = frozenset({"user1"})
A.find_user = lambda u: {"username": "999000111", "member": "user1"} if u == "999000111" else None
coder = A._compose_turn_content("999000111", "hola", [], [], "programmer", project="fracciones")
check("somebody who writes code is not told what a non-programmer needs",
      "not a programmer" not in coder and "The person writes code" in coder
      and coder.find("[When a piece of work lands]") > coder.find("[Asking without making anybody type]"),
      coder[-900:])
check("nobody else is taken for one", "exception to rule 1" in A._offers_block("programmer", "999000222")
      and A._offers_block("teacher", "999000111") == "")
turn = A._compose_turn_content("999000111", "flies in the yard", [], [], "architect")
check("the architect talks first, and that is the last rule it reads",
      turn.index("[Talk first, design when told]") > turn.index("[Asking without making anybody type]"))
check("  and so does the designer, and nobody else",
      [s for s in A.CHAT_SPACES if A._offers_block(s) == A._TALK_BLOCK] == ["designer", "architect"],
      [s for s in A.CHAT_SPACES if A._offers_block(s) == A._TALK_BLOCK])
check("  not when it is commissioned: nobody is there to answer",
      "[Talk first" not in A._delegate_prompt({"caller": "teacher", "target": "architect", "username": "999000111",
                                               "goal": 0, "brief": "a plan"}))
turn = {"backend": "opencode", "space": "programmer", "user": "999000111", "project": "fracciones",
        "text": "Fixed in src/a.cpp:14.", "cond": A.threading.Condition(), "events": []}
check("and no buttons are added to their answers", A._offers_fallback(turn) == "" and turn["text"].endswith("14."))
check("standing context stays standing",
      text.count(A.STANDING_OPEN) == 1 and text.find("[When a piece of work lands]")
      < text.find(A.STANDING_CLOSE),
      "outside the markers it would be stored in history on every turn")

# --- and when the model leaves the block out anyway, home-core adds it --------
# Measured: with the instruction in both the agent file and the standing
# context, kimi-k2.7-code still ended in prose. The offer cannot depend on the
# model, so this is the part that actually guarantees a button.

import threading


def fake_turn(backend, space, text, project=None):
    return {'backend': backend, 'space': space, 'text': text, 'project': project,
            'user': 'user1', 'events': [], 'cond': threading.Condition(),
            'done': False, 'id': 't1'}


t = fake_turn('opencode', 'programmer', 'Hecho.\n\n- Rama: alfred/x\n- Commit: abc')
added = A._offers_fallback(t)
check("an opencode turn that ended in prose gets a block appended",
      added.startswith('\n\n:::ask') and t['text'].endswith(':::'),
      "the buttons the agent was asked to end with are still missing")
check("it always offers to carry on",
      A.t_for('user1', 'programmer.offer_continue') in t['text'])
check("and to put the work on master",
      A.t_for('user1', 'programmer.offer_merge') in t['text'])
check("no deploy offered for a project this side knows nothing about",
      A.t_for('user1', 'programmer.offer_deploy') not in t['text'],
      "offering a deploy with no script to run is a button that fails")
check("the block was also streamed to the page",
      any(e.get('text') == added for e in t['events']),
      "appended to history but never shown is a button nobody saw")

t2 = fake_turn('opencode', 'programmer', 'Listo.\n\n:::ask\nq: ¿Sigo?\n- A\n:::')
check("a turn that already has a block is left alone",
      A._offers_fallback(t2) == '' and t2['text'].count(':::ask') == 1,
      "two sets of buttons for one question")

t3 = fake_turn('nanobot', 'programmer', 'Hecho.')
check("a nanobot turn is left alone", A._offers_fallback(t3) == '' and t3['text'] == 'Hecho.',
      "nanobot's own persona handles its offers")

t4 = fake_turn('opencode', 'teacher', 'Hecho.')
check("a space with no project is left alone",
      A._offers_fallback(t4) == '' and t4['text'] == 'Hecho.')

t5 = fake_turn('opencode', 'programmer', '')
check("an empty answer gets no buttons",
      A._offers_fallback(t5) == '',
      "buttons under an error would offer to merge work that does not exist")

merge_label = A.t_for('user1', 'programmer.offer_merge')
keep_label = A.t_for('user1', 'programmer.offer_continue')
t6 = fake_turn('opencode', 'programmer', 'The build still fails.')
t6['last_step_failed'] = True
got = A._offers_fallback(t6)
check("a turn that stopped or failed offers to keep working, not to publish (2026-11-29)",
      keep_label in got and merge_label not in got, got)
_saved_get = A._project_get
A._project_get = lambda slug, user=None: {
    'custom_instructions': "Trunk is master. **Never push to `staging` or `master`, and never merge into them**.",
    'has_deploy_script': True}
t7 = fake_turn('opencode', 'programmer', 'Committed on alfred/linux-port.', project='demo')
got = A._offers_fallback(t7)
check("a project whose notes forbid merging into master is never offered it",
      keep_label in got and merge_label not in got
      and A.t_for('user1', 'programmer.offer_deploy') not in got, got)
A._project_get = lambda slug, user=None: {'custom_instructions': "Run the tests before committing.",
                                          'has_deploy_script': False}
t8 = fake_turn('opencode', 'programmer', 'Committed.', project='demo')
check("  one whose notes do not still is", merge_label in A._offers_fallback(t8))
A._project_get = _saved_get

print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
