"""The journal: balanced transactions, posted once."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from .accounts import contains, normalise
from .money import Money


class Unbalanced(ValueError):
    pass


class DuplicateTransaction(ValueError):
    pass


@dataclass
class Transaction:
    id: str
    date: date
    lines: list = field(default_factory=list)      # [(account, Money)]


def _canonical(txn: Transaction):
    lines = sorted((normalise(a), m.currency, m.amount) for a, m in txn.lines)
    return (txn.date, tuple(lines))


class Journal:
    def __init__(self):
        self.transactions: dict[str, Transaction] = {}

    def post(self, txn: Transaction) -> bool:
        if len(txn.lines) < 2:
            raise ValueError("a transaction has at least two lines")
        sums: dict[str, Money] = {}
        for account, money in txn.lines:
            normalise(account)
            if money.is_zero():
                raise ValueError("a line of zero")
            sums[money.currency] = sums[money.currency] + money if money.currency in sums else money
        if any(not s.is_zero() for s in sums.values()):
            raise Unbalanced(", ".join(f"{c} {s.amount}" for c, s in sorted(sums.items()) if not s.is_zero()))
        seen = self.transactions.get(txn.id)
        if seen is not None:
            if _canonical(seen) == _canonical(txn):
                return False
            raise DuplicateTransaction(txn.id)
        self.transactions[txn.id] = Transaction(txn.id, txn.date, [(normalise(a), m) for a, m in txn.lines])
        return True

    def lines(self):
        for txn in self.transactions.values():
            yield from txn.lines

    def balance(self, account: str, currency: str) -> Money:
        total = Money(0, currency)
        for name, money in self.lines():
            if money.currency == total.currency and contains(account, name):
                total = total + money
        return total

    def accounts(self) -> list[str]:
        return sorted({name for name, _ in self.lines()})

    def own_lines(self) -> dict[str, list[Money]]:
        out: dict[str, list[Money]] = defaultdict(list)
        for name, money in self.lines():
            out[name].append(money)
        return out
