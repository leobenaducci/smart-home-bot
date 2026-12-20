from datetime import date
from decimal import Decimal

import pytest

from ledger import Journal, Money, Rates, Transaction, Unbalanced
from ledger.report import format_table, trial_balance


def txn(id, *lines):
    return Transaction(id, date(2026, 12, 1), list(lines))


def test_money_rounds_half_away_from_zero():
    assert Money("0.125", "usd").amount == Decimal("0.13")
    assert Money("-0.125", "USD").amount == Decimal("-0.13")
    assert Money(3, "EUR") + Money("0.5", "EUR") == Money("3.50", "EUR")


def test_convert_from_usd():
    r = Rates()
    r.set("EUR", "0.92")
    assert r.convert(Money("10.00", "USD"), "EUR") == Money("9.20", "EUR")


def test_balances_per_account():
    j = Journal()
    assert j.post(txn("t1", ("Assets:Bank", Money(100, "USD")), ("income:salary", Money(-100, "USD"))))
    assert j.post(txn("t2", ("expenses:food", Money("12.50", "USD")), ("assets:bank", Money("-12.50", "USD"))))
    assert j.balance("assets:bank", "USD") == Money("87.50", "USD")
    assert j.balance("assets", "USD") == Money("87.50", "USD")


def test_each_currency_must_balance():
    j = Journal()
    with pytest.raises(Unbalanced):
        j.post(txn("fx", ("assets:eur", Money(10, "EUR")), ("assets:usd", Money(-10, "USD"))))
    with pytest.raises(Unbalanced):
        j.post(txn("t", ("a", Money(10, "USD")), ("b", Money(-9, "USD"))))


def test_table():
    j = Journal()
    j.post(txn("t1", ("assets:bank", Money("1234.5", "USD")), ("equity", Money("-1234.5", "USD"))))
    j.post(txn("t2", ("expenses", Money(12, "USD")), ("assets:bank", Money(-12, "USD"))))
    rows = trial_balance(j, Rates(), "USD")
    assert format_table(rows) == (
        "assets:bank    1,222.50\n"
        "equity       (1,234.50)\n"
        "expenses          12.00\n"
    )
