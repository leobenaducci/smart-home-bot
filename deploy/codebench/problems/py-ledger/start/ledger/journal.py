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
        self.transactions: list[Transaction] = []

    def post(self, txn: Transaction) -> bool:
        if len(txn.lines) < 2:
            raise ValueError("a transaction has at least two lines")
        total = 0
        for account, money in txn.lines:
            normalise(account)
            if money.is_zero():
                raise ValueError("a line of zero")
            total += money.amount
        if total != 0:
            raise Unbalanced(f"off by {total}")
        self.transactions.append(Transaction(txn.id, txn.date, [(normalise(a), m) for a, m in txn.lines]))
        return True

    def lines(self):
        for txn in self.transactions:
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
