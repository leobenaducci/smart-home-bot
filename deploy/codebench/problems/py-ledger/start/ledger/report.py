"""Trial balance and a plain-text table of it."""
from __future__ import annotations

from .journal import Journal
from .money import Money, places
from .rates import Rates


def trial_balance(journal: Journal, rates: Rates, currency: str) -> list[tuple[str, Money]]:
    rows = []
    for account, monies in sorted(journal.own_lines().items()):
        by_currency: dict[str, Money] = {}
        for m in monies:
            by_currency[m.currency] = by_currency[m.currency] + m if m.currency in by_currency else m
        total = Money(0, currency)
        for m in by_currency.values():
            total = total + rates.convert(m, currency)
        if not total.is_zero():
            rows.append((account, total))
    return rows


def _amount(m: Money) -> str:
    return f"{m.amount:.{places(m.currency)}f}"


def format_table(rows: list[tuple[str, Money]]) -> str:
    if not rows:
        return ""
    names = max(len(a) for a, _ in rows)
    amounts = [_amount(m) for _, m in rows]
    width = max(len(x) for x in amounts)
    return "\n".join(f"{a.ljust(names)}  {x.rjust(width)}" for (a, _), x in zip(rows, amounts)) + "\n"
