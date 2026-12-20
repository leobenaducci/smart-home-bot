"""Money: an exact amount in one currency, rounded to its minor unit."""
from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

MINOR_UNITS = {"JPY": 0, "CLP": 0, "KWD": 3, "BHD": 3}


class CurrencyMismatch(ValueError):
    pass


def places(currency: str) -> int:
    return MINOR_UNITS.get(currency.upper(), 2)


def quantum(currency: str) -> Decimal:
    return Decimal(1).scaleb(-places(currency))


def to_decimal(value) -> Decimal:
    if isinstance(value, bool):
        raise TypeError("not an amount")
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, (int, str, Decimal)):
        return Decimal(value)
    raise TypeError(f"not an amount: {value!r}")


def round_to(value: Decimal, currency: str, rounding=ROUND_HALF_UP) -> Decimal:
    return value.quantize(quantum(currency), rounding=rounding)


class Money:
    __slots__ = ("amount", "currency")

    def __init__(self, amount, currency: str):
        self.currency = currency.upper()
        self.amount = round_to(to_decimal(amount), self.currency)

    def _same(self, other: "Money") -> None:
        if not isinstance(other, Money):
            raise TypeError("Money only adds to Money")
        if other.currency != self.currency:
            raise CurrencyMismatch(f"{self.currency} and {other.currency}")

    def __add__(self, other: "Money") -> "Money":
        self._same(other)
        return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: "Money") -> "Money":
        self._same(other)
        return Money(self.amount - other.amount, self.currency)

    def __neg__(self) -> "Money":
        return Money(-self.amount, self.currency)

    def __mul__(self, n) -> "Money":
        if isinstance(n, (bool, float)) or not isinstance(n, (int, Decimal)):
            raise TypeError("Money multiplies by an int or a Decimal")
        return Money(self.amount * n, self.currency)

    __rmul__ = __mul__

    def __eq__(self, other) -> bool:
        return isinstance(other, Money) and (self.currency, self.amount) == (other.currency, other.amount)

    def __hash__(self) -> int:
        return hash((self.currency, self.amount))

    def is_zero(self) -> bool:
        return self.amount == 0

    def allocate(self, ratios) -> list["Money"]:
        ratios = [to_decimal(r) for r in ratios]
        if not ratios or any(r < 0 for r in ratios) or sum(ratios) == 0:
            raise ValueError("ratios are non-negative and not all zero")
        total = sum(ratios)
        q = quantum(self.currency)
        exact = [self.amount * r / total for r in ratios]
        parts = [e.quantize(q, rounding=ROUND_DOWN) for e in exact]
        left = int((self.amount - sum(parts)) / q)          # minor units left over, signed
        step = q if left > 0 else -q
        order = sorted(range(len(parts)), key=lambda i: (-abs(exact[i] - parts[i]), i))
        for i in order[:abs(left)]:
            parts[i] += step
        return [Money(p, self.currency) for p in parts]

    def __repr__(self) -> str:
        return f"Money('{self.amount}', '{self.currency}')"
