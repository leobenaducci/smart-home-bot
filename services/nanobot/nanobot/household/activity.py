"""household: is this turn working, when it has nothing to show yet?

The API moves a turn that has gone silent to the background, and it only heard
words, thoughts and tools starting. A model writing a long tool call -- a page,
a part for the CAD program -- is silent for a minute or more while its
arguments stream, and so is a tool that takes that long; both were cut and the
work started again from nothing (2026-12-27: an architect's part, 60 s into the
call that built it). The provider has its own limit on a stream that stops.
"""

from __future__ import annotations

import contextvars
import time


class Activity:
    def __init__(self) -> None:
        self.at = 0.0  # time.monotonic() of the last sign of life
        self._tools: dict[str, int] = {}

    def tick(self) -> None:
        self.at = time.monotonic()

    def tool_started(self, call_id: str) -> None:
        self._tools[call_id] = self._tools.get(call_id, 0) + 1
        self.tick()

    def tool_ended(self, call_id: str) -> None:
        self._tools.pop(call_id, None)
        self.tick()

    def last(self) -> float:
        """The last sign of life; now, while a tool is running."""
        return time.monotonic() if self._tools else self.at


ACTIVITY: contextvars.ContextVar[Activity | None] = contextvars.ContextVar("household_activity", default=None)


def tick() -> None:
    if (activity := ACTIVITY.get()) is not None:
        activity.tick()
