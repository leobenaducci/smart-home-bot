from datetime import datetime as dt

import pytest

from cronspec import parse


def nxt(expr, when):
    return parse(expr).next_after(when)


def test_every_minute():
    assert nxt("* * * * *", dt(2026, 3, 4, 10, 0, 30)) == dt(2026, 3, 4, 10, 1)
    assert nxt("* * * * *", dt(2026, 3, 4, 10, 0)) == dt(2026, 3, 4, 10, 1)


def test_lists_ranges_steps():
    assert nxt("*/15 * * * *", dt(2026, 1, 1, 9, 7)) == dt(2026, 1, 1, 9, 15)
    assert nxt("0 9-17 * * *", dt(2026, 1, 1, 17, 30)) == dt(2026, 1, 2, 9, 0)
    assert nxt("30 8,20 * * *", dt(2026, 1, 1, 8, 30)) == dt(2026, 1, 1, 20, 30)


def test_rollover():
    assert nxt("0 0 1 * *", dt(2026, 12, 15, 12, 0)) == dt(2027, 1, 1, 0, 0)
    assert nxt("59 23 31 12 *", dt(2026, 12, 31, 23, 59)) == dt(2027, 12, 31, 23, 59)


def test_weekdays():
    # 2026-12-18 is a Friday.
    assert nxt("0 7 * * 1-5", dt(2026, 12, 18, 8, 0)) == dt(2026, 12, 21, 7, 0)
    assert nxt("0 7 * * SAT", dt(2026, 12, 18, 8, 0)) == dt(2026, 12, 19, 7, 0)


def test_matches():
    s = parse("15 10 * * *")
    assert s.matches(dt(2026, 5, 5, 10, 15, 59))
    assert not s.matches(dt(2026, 5, 5, 10, 16))


def test_rejects():
    for bad in ["* * * *", "60 * * * *", "* 24 * * *", "*/0 * * * *", "5-1 * * * *", "@reboot"]:
        with pytest.raises(ValueError):
            parse(bad)
