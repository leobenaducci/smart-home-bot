"""household: the shell cannot read the gateway's credentials from /proc."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or os.geteuid() == 0,
                                reason="needs Linux and a non-root user")

PROBE = r"""
import os, subprocess, sys
os.environ["ZZ_SECRET"] = "zz-not-for-the-shell"
from nanobot.household.hardening import keep_environ_private
if sys.argv[1] == "private":
    assert keep_environ_private()
cmd = f"cat /proc/{os.getpid()}/environ"
r = subprocess.run(["sh", "-c", cmd], capture_output=True, env={"PATH": os.environ["PATH"]})
print("LEAK" if b"zz-not-for-the-shell" in r.stdout else "HIDDEN")
"""


def _probe(mode: str) -> str:
    # The variable is set before exec so it is in the process's environ block.
    env = {**os.environ, "ZZ_SECRET": "zz-not-for-the-shell", "PYTHONPATH": str(ROOT)}
    out = subprocess.run([sys.executable, "-c", PROBE, mode], capture_output=True, text=True,
                         env=env, timeout=30)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_without_it_the_shell_reads_every_credential():
    """The hole, 2026-12-04: `cat /proc/1/environ` from the exec tool."""
    assert _probe("open") == "LEAK"


def test_a_private_process_hides_its_environ_from_its_own_shell():
    assert _probe("private") == "HIDDEN"


def test_the_gateway_turns_it_on_and_the_watcher_starts_empty():
    gateway = (ROOT / "nanobot/cli/gateway.py").read_text()
    assert "keep_environ_private()" in gateway
    entry = (ROOT / "docker/household/entrypoint.sh").read_text()
    watcher = entry[entry.index("env -i PATH="):]
    assert "/bin/sh -c \"$FAMILY_SYNC\"" in watcher and "( while sleep" not in entry
