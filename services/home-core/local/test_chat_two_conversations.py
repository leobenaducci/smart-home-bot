"""A turn running in one conversation does not hold the box in another.

Run: python local/test_chat_two_conversations.py

Ask the Programmer something in one project, press «+ New», ask something in
another: the second used to be queued behind the first -- `busy` belonged to
the page, not to the conversation on screen -- so it waited for an answer it
had nothing to do with, while the server runs two conversations side by side.

Pinned in the page's source: leaving a conversation lets go of its turn
(`releaseView` in both doors out), and a turn ending only clears `busy` when
the view still holds it, so it cannot unlock the box under a turn that started
after it in the new conversation.
"""
import os
import re

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates", "chat.html")
page = open(SRC, encoding="utf-8").read()
failures = []


def check(label, cond):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        failures.append(label)


def body(name):
    m = re.search(r"\n  (?:async )?function " + name + r"\([^)]*\) \{(.*?)\n  \}", page, re.S)
    return m.group(1) if m else ""


check("«+ New» lets go of the turn on screen", "releaseView()" in body("startNewChat"))
check("opening another conversation does too", "releaseView()" in body("openSessionEntry"))
rel = body("releaseView")
check("letting go clears busy and forgets the attachment",
      "busy = false" in rel and "delete attachedTurns[currentTurnId]" in rel)
for fn in ("send", "tailTurn"):
    b = body(fn)
    check(f"{fn} takes the view when it starts", "var held = holdView();" in b)
    check(f"{fn} clears busy only while it holds the view",
          "busy = false" in b and re.search(r"if \(viewTurn === held\) \{[^}]*busy = false", b) is not None
          and not re.search(r"^\s*busy = false;", b, re.M))

if failures:
    raise SystemExit(f"{len(failures)} failed")
print("all checks passed")
