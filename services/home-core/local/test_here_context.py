"""Where in the house the person is, from their phone: shape check and context line.

Run: python local/test_here_context.py   (needs Flask; skips without it)
"""
import os
import shutil
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__))
try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-here-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "999000111", "nanobot_id": 2}]')
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


v = A._valid_here
check("a sure room passes", v({"here": {"room": "Oficina", "confidence": "high"}}) ==
      {"room": "Oficina", "confidence": "high", "alt": []})
check("nothing, or a malformed value, is None",
      v({}) is None and v({"here": "Oficina"}) is None and v({"here": {"room": "", "confidence": "high"}}) is None
      and v({"here": {"room": "X", "confidence": "certain"}}) is None)
check("alternatives are kept, at most two", v({"here": {"room": "A", "confidence": "low", "alt": ["B", "C", "D"]}})["alt"] == ["B", "C"])

line = A._here_line
check("sure", "is in: Oficina" in line({"room": "Oficina", "confidence": "high", "alt": []}))
check("probably", "probably in: Living" in line({"room": "Living", "confidence": "medium", "alt": []}))
check("unsure names both rooms", "might be in: Living or Comedor" in line({"room": "Living", "confidence": "low", "alt": ["Comedor"]}))

msg = A._compose_turn_content("999000111", "prendé la luz", [], [], "", here={"room": "Oficina", "confidence": "high", "alt": []})
text = msg if isinstance(msg, str) else " ".join(p.get("text", "") for p in msg if isinstance(p, dict))
check("the turn carries it as turn context, above the words", A.TURN_OPEN in text and "is in: Oficina" in text
      and text.index("is in: Oficina") < text.index("prendé la luz"), text[:300])
plain = A._compose_turn_content("999000111", "hola", [], [], "")
plain = plain if isinstance(plain, str) else str(plain)
check("without it, no line", "In the house" not in plain)

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} check(s) failed"); sys.exit(1)
print("all checks passed")
