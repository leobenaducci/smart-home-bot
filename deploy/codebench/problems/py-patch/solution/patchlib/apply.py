"""Applying a unified diff (one file's worth) to a text, as `patch` does.

A text is a sequence of lines split at "\\n" only; every line ends with "\\n"
except, possibly, the last. Lines are compared exactly -- a "\\r" before the
"\\n" is part of the line, and a line without its "\\n" is not the same line
as one with it.

The diff
--------
Lines before the first hunk header (`diff ...`, `index ...`, `--- a/x`,
`+++ b/x`, anything) are ignored. From the first hunk header on, the diff is
hunks and nothing else. A hunk is a header

    @@ -A[,B] +C[,D] @@ optional text

(B and D are 1 when left out) followed by its body, one line per entry:

    " text"   a context line: in the old text and in the new
    "-text"   a line only in the old text
    "+text"   a line only in the new text
    ""        an empty line: a context line holding an empty line (some
              tools strip the space)
    "\\ No newline at end of file"
              the entry before this one has no "\\n" (this line is not an
              entry and does not count)

The body ends once it holds B old lines (context and "-") and D new lines
(context and "+"); a "\\ No newline" line straight after is still part of it.
A body that runs out, or a line that is none of the above where an entry is
due, or anything but a hunk header (or the end) after a hunk, is a
PatchError. A diff with no hunk at all is a PatchError too.

A hunk's old lines start at line A of the old text (counting from 1); when B
is 0 the hunk only inserts, and its new lines go after old line A (A = 0: at
the very start). With `reverse=True` the diff is read the other way round:
"-" and "+" swap, and so do A,B and C,D.

Where a hunk goes
-----------------
Hunks apply in order, each at or after the end of the one before (they may
not overlap or go backwards). A hunk's expected position is where A says,
moved by the *offset* at which the previous hunk actually applied (found
position minus expected position; 0 for the first hunk). If the hunk's old
lines are not there, the nearest position where they are is used, searching
outward one line at a time and, at equal distance, trying the earlier
position first.

If no position matches, and `fuzz` > 0, the hunk is tried again with its
first context line and its last context line left out -- only context lines
at the very start or end of the hunk, as many as there are, up to one at
each end -- then with up to two at each end, and so on up to `fuzz`. Lines
left out of the match are left as the old text has them. Leaving out k
leading context lines moves the expected position down by k; the offset for
the next hunk is measured from that moved position.

Every PatchError has a `hunk`: a hunk's number, counting from 1, or None.
These errors carry the number of the hunk they are in:
  - a hunk that cannot be placed;
  - a line starting "@@" that is not a valid header (the number is the one
    this hunk would have had);
  - a body that runs out, or that holds a line that is not an entry, or a
    line that would go past B old lines or D new lines.
These carry None: a diff with no hunk at all, and a line not starting "@@"
where a header is due after a complete hunk.
apply() returns the new text and never changes anything when it raises.
"""
from __future__ import annotations


import re
from dataclasses import dataclass, field

_HEADER = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)")
_NO_NEWLINE = "\\ No newline at end of file"


class PatchError(Exception):
    def __init__(self, message: str, hunk: int | None = None):
        super().__init__(message)
        self.hunk = hunk


@dataclass
class _Hunk:
    a: int
    b: int
    c: int
    d: int
    entries: list = field(default_factory=list)   # [op, text, has_newline]


def _split(text: str) -> list[tuple[str, bool]]:
    parts = text.split("\n")
    lines = [(p, True) for p in parts[:-1]]
    if parts[-1]:
        lines.append((parts[-1], False))
    return lines


def _parse(diff: str) -> list[_Hunk]:
    rows = diff.split("\n")
    if rows and rows[-1] == "":
        rows.pop()
    i = 0
    while i < len(rows) and not rows[i].startswith("@@"):
        i += 1
    hunks: list[_Hunk] = []
    while i < len(rows):
        number = len(hunks) + 1
        m = _HEADER.fullmatch(rows[i])
        if not m:
            raise PatchError(f"not a hunk header: {rows[i][:60]!r}", number if rows[i].startswith("@@") else None)
        h = _Hunk(int(m[1]), int(m[2] if m[2] is not None else 1), int(m[3]), int(m[4] if m[4] is not None else 1))
        i += 1
        old = new = 0
        while old < h.b or new < h.d:
            if i >= len(rows):
                raise PatchError("the hunk ends early", number)
            row = rows[i]
            if row == _NO_NEWLINE:
                if not h.entries:
                    raise PatchError("a no-newline marker with no line before it", number)
                h.entries[-1][2] = False
                i += 1
                continue
            op, text = (" ", "") if row == "" else (row[0], row[1:])
            if op not in " -+":
                raise PatchError(f"not a hunk line: {row[:60]!r}", number)
            old += op in " -"
            new += op in " +"
            if old > h.b or new > h.d:
                raise PatchError("more lines than the header says", number)
            h.entries.append([op, text, True])
            i += 1
        if i < len(rows) and rows[i] == _NO_NEWLINE:
            if not h.entries:
                raise PatchError("a no-newline marker with no line before it", number)
            h.entries[-1][2] = False
            i += 1
        hunks.append(h)
    if not hunks:
        raise PatchError("no hunks")
    return hunks


def _candidates(expected: int, low: int, high: int):
    """Positions from `expected` outward, the earlier first at equal distance."""
    if low > high:
        return
    for dist in range(0, max(abs(expected - low), abs(high - expected)) + 1):
        for pos in ((expected,) if dist == 0 else (expected - dist, expected + dist)):
            if low <= pos <= high:
                yield pos


def apply(original: str, diff: str, *, fuzz: int = 0, reverse: bool = False) -> str:
    """The text `diff` makes of `original`, or PatchError."""
    text = _split(original)
    hunks = _parse(diff)
    out: list[tuple[str, bool]] = []
    done = 0          # old lines consumed
    offset = 0
    for number, h in enumerate(hunks, 1):
        drop, add = ("+", "-") if reverse else ("-", "+")
        start, count = (h.c, h.d) if reverse else (h.a, h.b)
        entries = [(op, t, nl) for op, t, nl in h.entries]
        old = [(t, nl) for op, t, nl in entries if op in (" ", drop)]
        new = [(t, nl) for op, t, nl in entries if op in (" ", add)]
        lead = next((k for k, e in enumerate(entries) if e[0] != " "), len(entries))
        trail = next((k for k, e in enumerate(reversed(entries)) if e[0] != " "), len(entries))
        stated = start if count == 0 else start - 1
        placed = None
        tried = set()
        for k in range(fuzz + 1):
            dl, dt = min(k, lead), min(k, trail)
            if (dl, dt) in tried:
                continue
            tried.add((dl, dt))
            o = old[dl:len(old) - dt]
            n = new[dl:len(new) - dt]
            expected = stated + dl + offset
            for pos in _candidates(expected, done, len(text) - len(o)):
                if text[pos:pos + len(o)] == o:
                    placed = (pos, o, n, stated + dl)
                    break
            if placed:
                break
        if not placed:
            raise PatchError(f"hunk {number} does not apply", number)
        pos, o, n, moved = placed
        out.extend(text[done:pos])
        out.extend(n)
        done = pos + len(o)
        offset = pos - moved
    out.extend(text[done:])
    return "".join(t + ("\n" if nl else "") for t, nl in out)
