"""Cron schedules, as Vixie cron (the cron on most Linux systems) reads them.

An expression is five fields separated by runs of spaces or tabs, with any
leading or trailing whitespace ignored:

    minute (0-59)  hour (0-23)  day-of-month (1-31)  month (1-12)  day-of-week (0-7)

Each field is a comma-separated list of items. An item is

    *           every value of the field
    N           one value
    A-B         A to B inclusive; A > B is an error (no wrapping round)
    */S         every S-th value from the field's lowest: */15 in the minute
                field is 0, 15, 30, 45
    A-B/S       every S-th value from A up to B: 10-50/15 is 10, 25, 40
    N/S         every S-th value from N up to the field's highest: 5/20 in
                the minute field is 5, 25, 45

S is a whole number of at least 1. Every value must lie in its field's range.
The month field also takes JAN to DEC, and the day-of-week field SUN to SAT,
in any case, wherever a number may stand (MON-FRI, JAN/2). In day-of-week, 0
and 7 are both Sunday. Numbers are plain decimal digits (no sign).

Instead of five fields an expression may be one of these, in any case:

    @yearly, @annually   0 0 1 1 *
    @monthly             0 0 1 * *
    @weekly              0 0 * * 0
    @daily, @midnight    0 0 * * *
    @hourly              0 * * * *

Anything else -- the wrong number of fields, an unknown name or macro (@reboot
included), an empty item, a value out of range, a backwards range, a zero
step -- is a ValueError.

Which days match: a field counts as *restricted* unless its text begins with
"*" (so "*/2" in day-of-month is unrestricted, as Vixie cron reads it). When
day-of-month and day-of-week are both restricted, a day matches if EITHER
matches ("0 0 1,15 * MON" fires on the 1st, the 15th and every Monday). When
at most one is restricted, a day matches if BOTH match -- which, as the other
is unrestricted, means the restricted one decides. The month must match
either way.

Times are naive datetimes in one calendar; there is no time zone and no
daylight saving to think about.
"""
from __future__ import annotations

from datetime import datetime


class Schedule:
    def matches(self, when: datetime) -> bool:
        """Whether the schedule fires in the minute `when` falls in (its
        seconds and microseconds are ignored)."""
        raise NotImplementedError

    def next_after(self, when: datetime) -> datetime:
        """The first minute strictly after `when` at which the schedule fires,
        with seconds and microseconds zero: from 10:00:30, "* * * * *" next
        fires at 10:01:00, and from 10:00:00 also at 10:01:00.

        The calendar repeats every 400 years, so if nothing matches within
        the 400 years after `when`, nothing ever will: raise ValueError then,
        promptly -- "0 0 30 2 *" must not loop or take seconds to say so. A
        schedule that fires rarely but does fire ("0 0 29 2 *" from 2097:
        2104-02-29, since 2100 is not a leap year) is found just as promptly.
        """
        raise NotImplementedError


def parse(expression: str) -> Schedule:
    """The Schedule for a cron expression, or ValueError."""
    raise NotImplementedError
