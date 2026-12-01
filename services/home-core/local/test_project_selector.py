"""The Programmer's project selector: reachable, and right before it is asked.

Two failures, one visible and one not, and they compounded.

The selector is populated by a fetch. Until it resolved, the only option was
the placeholder, so `activeProject()` answered null and a message typed in that
window went with **no project at all** -- and the Programmer replied "necesito
saber a qué proyecto te refieres" about the project the person could see
selected on screen, because by the time they read the reply the list had
arrived. Nothing logged, nothing failed; the selector simply looked decorative.

The other half is why they were typing blind: on a phone the header did not fit
and did not wrap, so it was cut off at the right edge -- the selector half
visible, "Projects" sliced down the middle, "Credentials" gone.

Both are structural, so this reads the template source. Run:
python local/test_project_selector.py
"""
import re
import sys
from pathlib import Path

CHAT = Path(__file__).resolve().parent / "templates" / "chat.html"
src = CHAT.read_text(encoding="utf-8")

failures = []


def check(name, ok, why=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else "  -- " + why))
    if not ok:
        failures.append(name)


# --- the project is the conversation's, never a remembered choice -----------
# The selector, its remembered choice and its race are gone (2026-12-01): a
# conversation belongs to one project, started from that project's heading.
# test_conversation_project.py pins the new behaviour.

check("no remembered project chooses the next conversation's",
      "getItem('programador-project')" not in src,
      "a remembered default is what made one conversation drift between projects")

# --- and the controls are actually on screen --------------------------------

check("the Programmer controls are wrapped", 'id="project-bar"' in src,
      "without a wrapper the phone cannot move them off the title's row")

bar = re.search(r'<div id="project-bar">(.*?)</div>', src, re.S)
check("the wrapper holds all three controls",
      bool(bar) and all(x in bar.group(1) for x in
                        ('id="project-label"', 'id="project-btn"',
                         'id="credential-btn"')),
      "one left outside the wrapper is the one that gets clipped")

check("the wrapper is transparent on wide screens",
      re.search(r'#project-bar \{ display: contents; \}', src) is not None,
      "without display:contents the wrapper changes the desktop layout too")

phone = re.search(r'@media \(max-width:580px\) \{(.*?)\n    \}', src, re.S)
check("there is a phone media query", bool(phone))
if phone:
    rules = phone.group(1)
    check("the header may wrap on a phone", "flex-wrap: wrap" in rules,
          "no wrap means the overflow is clipped rather than moved")
    check("the title can give way", re.search(r'header h1 \{[^}]*min-width: 0', rules) is not None,
          "a flex item's min-width is its content: the h1 refuses to shrink and "
          "pushes the controls off the right edge")
    check("the controls get a row of their own",
          re.search(r'#project-bar \{[^}]*flex-basis: 100%', rules) is not None,
          "sharing the title's row is what did not fit in the first place")

print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
