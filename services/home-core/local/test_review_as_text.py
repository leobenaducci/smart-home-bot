"""The nightly review's JSON is written out for whoever reads the chat.

Run: python local/test_review_as_text.py   (needs node; skips without)

The review is a Programmer conversation whose reply must end in JSON -- fix
requests are filed from it -- and the chat showed that JSON raw. This runs the
chat page's own `reviewAsText` on it, and on JSON it must leave alone.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

if not shutil.which("node"):
    print("SKIP: no node here — this test needs a JavaScript runtime.")
    raise SystemExit(0)

SRC = (Path(__file__).parent / "templates" / "chat.html").read_text(encoding="utf-8")
JS = SRC[SRC.index("  var REVIEW_T ="):SRC.index("  /* A `:::goto` (or card, or ask) inside a bare fence")]
JS = re.sub(r"\{\{ t\('chat\.review\.(\w+)'\) \| tojson \}\}", r"'\1'", JS)

F = "```"
DOC = json.dumps({"summary": "A quiet day.", "issues": [
    {"title": "Slow lamp", "episodes": ["abc"], "what_happened": "It took {40 s}.",
     "likely_cause": "unclear", "where": "", "fix_idea": "Look.", "severity": "low"}]})
WANT = "A quiet day.\n\n**1. Slow lamp** (low)\nIt took {40 s}.\n- **cause:** unclear\n- **fix:** Look."
CASES = [
    ("bare JSON", DOC, WANT),
    ("in a json fence", f"{F}json\n{DOC}\n{F}", WANT),
    ("words before it are kept", f"I read the logs.\n\n{DOC}", f"I read the logs.\n\n{WANT}"),
    ("nothing found", '{"summary": "Fine.", "issues": []}', "Fine."),
    ("half of it, still being written", DOC[:60], DOC[:60]),
    ("other JSON stays JSON", f'{F}json\n{{"summary": "x", "total": 3}}\n{F}',
     f'{F}json\n{{"summary": "x", "total": 3}}\n{F}'),
    ("an ordinary reply", "Done.", "Done."),
]
script = JS + "\nconsole.log(JSON.stringify(" + json.dumps([c[1] for c in CASES]) + ".map(reviewAsText)));"
out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)

failures = 0
for (label, _, want), got in zip(CASES, out):
    ok = got == want
    failures += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'' if ok else '  <- ' + repr(got)}")
if failures:
    print(f"{failures} check(s) failed")
    sys.exit(1)
print("all checks passed")
