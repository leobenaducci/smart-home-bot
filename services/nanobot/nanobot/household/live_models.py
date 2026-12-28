"""household: the settings page switches a role's model without a deploy (2026-12-28).

``config.json`` is written at deploy, so a new model for the Designer meant
recreating every assistant, and the turns it was running with it. The page now
also writes ``live-models.json`` into the shared state every assistant mounts:

    {"everyday": {"model": "gpt-6-luna", "provider": "openai"}, "designer": ...}

Read when a role's model is chosen, so the next message runs on it. The deployer
writes the same file from the same settings, so it never says less than the
config. A role it does not name, and a file that is missing or broken, leave the
config's model; a model that cannot be built (no key) does too.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from loguru import logger

FILE = "live-models.json"
_seen: tuple[Any, dict[str, tuple[str, str]]] = (None, {})


def _path() -> Path:
    return Path(os.environ.get("NANOBOT_SHARED_STATE_DIR") or "/shared-state") / FILE


def _table() -> dict[str, tuple[str, str]]:
    global _seen
    path = _path()
    try:
        st = path.stat()
    except OSError:
        return {}
    stamp = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
    if stamp != _seen[0]:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            table = {str(role): (e["model"], e["provider"]) for role, e in doc.items()
                     if isinstance(e, dict) and e.get("model") and e.get("provider")}
        except (OSError, ValueError, AttributeError, TypeError, KeyError) as exc:
            logger.warning("{} unreadable ({}); keeping the models in use", path, exc)
            table = _seen[1]
        _seen = (stamp, table)
    return _seen[1]


def of(role: str) -> tuple[str, str] | None:
    """(model, provider) the settings page gives *role* now, or None."""
    return _table().get(role)


def strong() -> set[str]:
    """The models powerful and the professions run on now."""
    return {model for role, (model, _) in _table().items() if role != "everyday"}
