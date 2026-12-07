"""household: keep the gateway's own environment out of its shell's reach.

The exec tool hands a command only the variables in ``allowedEnvKeys``, but
the gateway itself holds every credential the container has, and its shell
runs as the same user: ``cat /proc/1/environ`` printed all 22 of them. On
2026-12-04 the assistant did exactly that to get the device service's token
and called the service around its own tool, renaming the wrong device.

A process that is not *dumpable* has its ``/proc/<pid>`` files owned by root,
so a same-uid process can no longer read its environ, memory or fds,
whatever the command looks like. A filter on command text would only stop
the spelling someone thought of. The cost is that nothing in the container
can attach a debugger to the gateway, which nothing here does.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys

PR_SET_DUMPABLE = 4
PR_GET_DUMPABLE = 3


def keep_environ_private() -> bool:
    """Make this process non-dumpable. True when it is (Linux only)."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
        return libc.prctl(PR_GET_DUMPABLE, 0, 0, 0, 0) == 0
    except OSError:
        return False
