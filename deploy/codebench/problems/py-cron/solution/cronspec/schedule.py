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

import re
from datetime import date, datetime, timedelta

_MACROS = {
    "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@hourly": "0 * * * *",
}
_MONTHS = {n: i for i, n in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}
_DAYS = {n: i for i, n in enumerate("SUN MON TUE WED THU FRI SAT".split())}
# (lowest, highest, names)
_FIELDS = [(0, 59, {}), (0, 23, {}), (1, 31, {}), (1, 12, _MONTHS), (0, 7, _DAYS)]
_DAYS_IN_400_YEARS = 146097


def _value(text: str, low: int, high: int, names: dict) -> int:
    if text.upper() in names:
        return names[text.upper()]
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError(f"not a value: {text!r}")
    n = int(text)
    if not low <= n <= high:
        raise ValueError(f"{n} is outside {low}-{high}")
    return n


def _field(text: str, low: int, high: int, names: dict) -> set[int]:
    out: set[int] = set()
    for item in text.split(","):
        if not item:
            raise ValueError("an empty item")
        rng, slash, step_text = item.partition("/")
        step = 1
        if slash:
            if not re.fullmatch(r"[0-9]+", step_text) or int(step_text) < 1:
                raise ValueError(f"a step must be 1 or more: {item!r}")
            step = int(step_text)
        if rng == "*":
            start, end = low, high
        elif "-" in rng:
            a, _, b = rng.partition("-")
            start, end = _value(a, low, high, names), _value(b, low, high, names)
            if start > end:
                raise ValueError(f"a backwards range: {item!r}")
        else:
            start = _value(rng, low, high, names)
            end = high if slash else start
        out.update(range(start, end + 1, step))
    return out


class Schedule:
    def __init__(self, minutes, hours, days, months, weekdays, days_restricted, weekdays_restricted):
        self.minutes, self.hours = sorted(minutes), sorted(hours)
        self.days, self.months = days, months
        self.weekdays = {0 if d == 7 else d for d in weekdays}
        self.days_restricted, self.weekdays_restricted = days_restricted, weekdays_restricted

    def _day_matches(self, d: date) -> bool:
        if d.month not in self.months:
            return False
        dom = d.day in self.days
        dow = (d.isoweekday() % 7) in self.weekdays
        if self.days_restricted and self.weekdays_restricted:
            return dom or dow
        return dom and dow

    def matches(self, when: datetime) -> bool:
        """Whether the schedule fires in the minute `when` falls in (its
        seconds and microseconds are ignored)."""
        return (when.minute in self.minutes and when.hour in self.hours
                and self._day_matches(when.date()))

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
        start = when.replace(second=0, microsecond=0) + timedelta(minutes=1)
        day = start.date()
        for n in range(_DAYS_IN_400_YEARS + 1):
            if n:
                day += timedelta(days=1)
            if not self._day_matches(day):
                continue
            after = (start.hour, start.minute) if n == 0 else (0, 0)
            for h in self.hours:
                if h < after[0]:
                    continue
                for m in self.minutes:
                    if (h, m) >= after:
                        return datetime(day.year, day.month, day.day, h, m)
        raise ValueError("this schedule never fires")


def parse(expression: str) -> Schedule:
    """The Schedule for a cron expression, or ValueError."""
    text = expression.strip()
    if text.startswith("@"):
        if text.lower() not in _MACROS:
            raise ValueError(f"unknown macro {text!r}")
        text = _MACROS[text.lower()]
    parts = text.split()
    if len(parts) != 5:
        raise ValueError(f"five fields, not {len(parts)}")
    sets = [_field(p, *spec) for p, spec in zip(parts, _FIELDS)]
    return Schedule(*sets, not parts[2].startswith("*"), not parts[4].startswith("*"))
