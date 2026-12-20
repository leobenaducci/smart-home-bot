"""Exchange rates, as units of each currency one USD buys."""
from __future__ import annotations

from decimal import Decimal, localcontext

from .money import Money, to_decimal


class Rates:
    def __init__(self):
        self.per_usd: dict[str, Decimal] = {"USD": Decimal(1)}

    def set(self, currency: str, per_usd) -> None:
        value = to_decimal(per_usd)
        if value <= 0:
            raise ValueError("a rate is positive")
        self.per_usd[currency.upper()] = value

    def convert(self, money: Money, to: str) -> Money:
        to = to.upper()
        if money.currency == to:
            return money
        with localcontext() as ctx:
            ctx.prec = 40
            exact = money.amount / self.per_usd[money.currency] * self.per_usd[to]
        return Money(exact, to)
