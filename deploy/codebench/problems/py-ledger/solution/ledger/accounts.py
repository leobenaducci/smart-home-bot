"""Account names: colon-separated paths, compared without case."""
from __future__ import annotations


def normalise(name: str) -> str:
    parts = [p.strip() for p in str(name).split(":")]
    if not parts or any(not p for p in parts):
        raise ValueError(f"not an account: {name!r}")
    return ":".join(parts).lower()


def contains(outer: str, inner: str) -> bool:
    """Whether `inner` is `outer` or one of the accounts under it."""
    outer, inner = normalise(outer), normalise(inner)
    return inner == outer or inner.startswith(outer + ":")
