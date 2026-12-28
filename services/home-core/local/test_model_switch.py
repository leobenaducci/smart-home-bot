#!/usr/bin/env python3
"""The Programmer's cloud model, switched on the settings page (docs/chatgpt.md).

The portal reads it as each turn starts, so a switch needs no restart; and one
maker out of credit must not keep the other from answering.
"""
import json
import os
import shutil
import sys
import tempfile

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here.")
    raise SystemExit(0)

SRC = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp(prefix="homecore-models-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns("__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
if not os.path.isdir("i18n"):
    shutil.copytree(os.path.join(SRC, "..", "..", "..", "i18n"), "i18n")
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)
with open("users.json", "w", encoding="utf-8") as f:
    json.dump([{"username": "999000111", "nanobot_id": 2}], f)
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


A.LIVE_MODELS_FILE = os.path.join(tmp, "live-models.json")
OPUS, SOL = "anthropic/claude-opus-5-6", "openai/gpt-6.2-sol"


def say(model):
    with open(A.LIVE_MODELS_FILE, "w", encoding="utf-8") as f:
        f.write(model if model.startswith("{") else json.dumps({"programmer_omp": {"model": model}}))


A.PROGRAMMER_CLOUD_OMP_MODEL = OPUS
check("no file: the model the deploy named", A._programmer_cloud_model() == OPUS)
say(SOL)
check("switched: the next turn asks for it", A._programmer_cloud_model() == SOL)
for bad in ("{half", "home/local", "openai/../x y"):
    say(bad)
    check(f"{bad!r} is not taken", A._programmer_cloud_model() == OPUS, A._programmer_cloud_model())
say(OPUS)
A._go_out.update(until=A.time.time() + 600, reset="", maker="anthropic")
check("Anthropic out of credit: the local model", A._go_is_out())
say(SOL)
check("  and switching to OpenAI ends that", not A._go_is_out())
A._go_out.update(until=A.time.time() + 600, reset="", maker="")
check("an outage of the older cloud path still counts", A._go_is_out())
A.PROGRAMMER_CLOUD_OMP_MODEL = ""
check("cloud turns not on omp: nothing is read", A._programmer_cloud_model() == "")

os.chdir("/")
shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} FAILED: " + ", ".join(failures))
    raise SystemExit(1)
print("all checks passed")
