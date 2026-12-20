import time
from datetime import datetime as dt

import pytest

from cronspec import parse


def nxt(expr, when):
    return parse(expr).next_after(when)


def fires(expr, when, n):
    s, out = parse(expr), []
    for _ in range(n):
        when = s.next_after(when)
        out.append(when)
    return out


def test_steps_from_a_start_and_within_a_range():
    assert [d.minute for d in fires("5/20 * * * *", dt(2026, 1, 1, 0, 0), 4)] == [5, 25, 45, 5]
    assert [d.minute for d in fires("10-50/15 * * * *", dt(2026, 1, 1, 0, 0), 4)] == [10, 25, 40, 10]
    assert [d.hour for d in fires("0 */6 * * *", dt(2026, 1, 1, 0, 0), 4)] == [6, 12, 18, 0]
    assert [d.minute for d in fires("1,2-4,50-59/5 * * * *", dt(2026, 1, 1, 0, 0), 6)] == [1, 2, 3, 4, 50, 55]


def test_names_any_case_and_sunday_twice():
    assert nxt("0 0 1 jan/3 *", dt(2026, 2, 1)) == dt(2026, 4, 1)
    assert nxt("0 0 * * Mon-fri", dt(2026, 12, 19, 12)) == dt(2026, 12, 21)
    assert nxt("0 0 * * 7", dt(2026, 12, 18)) == dt(2026, 12, 20)
    assert nxt("0 0 * * 0", dt(2026, 12, 18)) == dt(2026, 12, 20)
    assert nxt("0 0 * * 5-7", dt(2026, 12, 19, 1)) == dt(2026, 12, 20)
    assert nxt("0 0 * * */2", dt(2026, 12, 18)) == dt(2026, 12, 19)   # 0,2,4,6: Saturday
    assert nxt("0 0 1 DEC *", dt(2026, 12, 18)) == dt(2027, 12, 1)


def test_either_day_when_both_are_restricted():
    # The 1st, the 15th, and every Monday. 2026-12-18 is a Friday.
    got = fires("0 0 1,15 * MON", dt(2026, 12, 18), 4)
    assert got == [dt(2026, 12, 21), dt(2026, 12, 28), dt(2027, 1, 1), dt(2027, 1, 4)]
    assert nxt("0 0 13 * FRI", dt(2026, 12, 12)) == dt(2026, 12, 13)


def test_a_star_step_leaves_a_field_unrestricted():
    # Day-of-month "*/2" (the odd days) starts with "*", so both must match: odd Mondays.
    got = fires("0 0 */2 * MON", dt(2026, 12, 18), 3)
    assert got == [dt(2026, 12, 21), dt(2027, 1, 11), dt(2027, 1, 25)]
    # And the other way round.
    assert fires("0 0 13 * */1", dt(2026, 12, 1), 2) == [dt(2026, 12, 13), dt(2027, 1, 13)]


def test_macros():
    assert nxt("@hourly", dt(2026, 1, 1, 10, 0)) == dt(2026, 1, 1, 11, 0)
    assert nxt("@DAILY", dt(2026, 1, 1, 10, 0)) == dt(2026, 1, 2)
    assert nxt("@midnight", dt(2026, 1, 1, 10, 0)) == dt(2026, 1, 2)
    assert nxt("@weekly", dt(2026, 12, 18)) == dt(2026, 12, 20)
    assert nxt("@monthly", dt(2026, 12, 18)) == dt(2027, 1, 1)
    assert nxt("@yearly", dt(2026, 12, 18)) == dt(2027, 1, 1)
    assert nxt("@annually", dt(2026, 1, 1)) == dt(2027, 1, 1)
    assert nxt("  0 12   * *\t* ", dt(2026, 1, 1)) == dt(2026, 1, 1, 12)


def test_leap_days_and_never():
    assert nxt("0 0 29 2 *", dt(2097, 3, 1)) == dt(2104, 2, 29)
    assert nxt("0 0 29 2 *", dt(2024, 2, 28, 23, 59, 59)) == dt(2024, 2, 29)
    assert nxt("0 0 31 * *", dt(2026, 4, 1)) == dt(2026, 5, 31)
    for never in ["0 0 30 2 *", "0 0 31 4,6,9,11 *", "0 0 31 2-4/2 *"]:
        t0 = time.monotonic()
        with pytest.raises(ValueError):
            nxt(never, dt(2026, 1, 1))
        assert time.monotonic() - t0 < 3
    # With a restricted weekday it fires on February's Mondays: the month still decides.
    assert nxt("0 0 30 2 MON", dt(2026, 12, 18)) == dt(2027, 2, 1)


def test_matches_follows_the_same_day_rule():
    s = parse("0 0 1,15 * MON")
    assert s.matches(dt(2026, 12, 21))
    assert s.matches(dt(2027, 1, 1))
    assert not s.matches(dt(2026, 12, 22))
    assert not s.matches(dt(2026, 12, 21, 0, 1))


@pytest.mark.parametrize("bad", [
    "", "* * * * * *", "@reboot", "@every", "61 * * * *", "* * 0 * *", "* * 32 * *", "* * * 13 *",
    "* * * 0 *", "* * * * 8", "1,,2 * * * *", "1, * * * *", "*/ * * * *", "*/x * * * *", "-1 * * * *",
    "+1 * * * *", "1-2-3 * * * *", "* * * FOO *", "* * * * MONDAY", "* * * * FRI-SUN", "* * * MON *",
    "* * * * JAN", "a * * * *", "1.5 * * * *", "*-5 * * * *",
])
def test_rejects(bad):
    with pytest.raises(ValueError):
        parse(bad)
