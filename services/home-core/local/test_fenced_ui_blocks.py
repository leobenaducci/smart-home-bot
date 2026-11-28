"""A `:::ask` (or any `:::` block) the model put inside a code fence is still buttons.

Run: python local/test_fenced_ui_blocks.py   (needs node; skips without)

The prompts show these blocks inside ``` fences, and a model copies the fence
now and then. A closed one was already unwrapped. An opened one that was never
closed was not, and the unclosed fence turned the buttons into code along with
everything after them, the portal's retry offer included. This runs the chat
page's own `unwrapFencedUiBlocks` on both, and on the code blocks it must leave
alone.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

if not shutil.which("node"):
    print("SKIP: no node here — this test needs a JavaScript runtime.")
    raise SystemExit(0)

SRC = (Path(__file__).parent / "templates" / "chat.html").read_text(encoding="utf-8")
JS = SRC[SRC.index("  var FENCED_UI_RE"):SRC.index("  // Remove skill-invocation plumbing")]

F = "```"
ASK = ":::ask\nq: Next?\n- Leave it\n- Carry on\n:::"
RETRY = ":::ask\nq: The house model answered.\n- Retry on OpenCode Go\n:::"
CASES = [
    ("an unclosed fence before the block, the retry offer after it",
     f"Done.\n\n{F}\n{ASK}\n\n{RETRY}", f"Done.\n\n{ASK}\n\n{RETRY}"),
    ("a closed fence around the block",
     f"Done.\n{F}\n{ASK}\n{F}\nmore", f"Done.\n{ASK}\nmore"),
    ("a real code block earlier is kept, the stray opener dropped",
     f"{F}bash\nls\n{F}\n\n{F}\n{ASK}", f"{F}bash\nls\n{F}\n\n{ASK}"),
    ("a fence closing a code block right above the block is not an opener",
     f"{F}\ncode\n{F}\n{ASK}", f"{F}\ncode\n{F}\n{ASK}"),
    ("a code block that shows the syntax and closes further down stays code",
     f"{F}\n{ASK}\nand so on\n{F}", f"{F}\n{ASK}\nand so on\n{F}"),
]

script = JS + "\nconst cases = " + json.dumps([[i, o] for _, i, o in CASES]) + """;
console.log(JSON.stringify(cases.map(([i, o]) => unwrapFencedUiBlocks(i))));
"""
out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True,
                                check=True).stdout)

failures = 0
for (label, _, want), got in zip(CASES, out):
    ok = got == want
    failures += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'' if ok else '  <- ' + repr(got)}")
print()
if failures:
    print(f"{failures} check(s) failed")
    sys.exit(1)
print("all checks passed")
