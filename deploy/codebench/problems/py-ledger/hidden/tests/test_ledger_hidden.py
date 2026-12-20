from datetime import date
from decimal import Decimal

import pytest

from ledger import CurrencyMismatch, DuplicateTransaction, Journal, Money, Rates, Transaction, Unbalanced
from ledger.report import format_table, trial_balance


def txn(id, *lines, day=1):
    return Transaction(id, date(2026, 12, day), list(lines))


def test_minor_units():
    assert Money("2.5", "jpy").amount == Decimal("3")
    assert Money("-2.5", "JPY").amount == Decimal("-3")
    assert Money("1.2345", "KWD").amount == Decimal("1.235")
    assert Money("1999.5", "CLP").amount == Decimal("2000")
    assert Money("1.005", "EUR").amount == Decimal("1.01")


def test_floats_by_their_shortest_form():
    assert Money(2.675, "USD").amount == Decimal("2.68")
    assert Money(1.005, "USD").amount == Decimal("1.01")
    assert Money(0.1, "USD") + Money(0.2, "USD") == Money("0.30", "USD")


def test_arithmetic():
    assert Money("10.00", "USD") * 3 == Money(30, "USD")
    assert Money("0.10", "USD") * Decimal("0.25") == Money("0.03", "USD")
    assert -Money(5, "USD") == Money(-5, "USD")
    with pytest.raises(CurrencyMismatch):
        Money(1, "USD") + Money(1, "EUR")
    with pytest.raises(CurrencyMismatch):
        Money(1, "USD") - Money(1, "EUR")


def test_allocate_by_largest_loss():
    parts = Money("100.00", "USD").allocate([1, 1, 1])
    assert [p.amount for p in parts] == [Decimal("33.34"), Decimal("33.33"), Decimal("33.33")]
    # 0.05 by 3:7 is 0.015 and 0.035: both lose 0.005; the earlier part wins.
    assert [p.amount for p in Money("0.05", "USD").allocate([3, 7])] == [Decimal("0.02"), Decimal("0.03")]
    # 10 by 1:2:2:2 is 1.4285.. and 2.8571.. x3; rounded down, 1.42 lost the most and 2.85s
    # the same: three cents left go to the first part, then the earlier 2.85s.
    got = [p.amount for p in Money(10, "USD").allocate([1, 2, 2, 2])]
    assert got == [Decimal("1.43"), Decimal("2.86"), Decimal("2.86"), Decimal("2.85")]
    neg = [p.amount for p in Money("-100.00", "USD").allocate([1, 1, 1])]
    assert neg == [Decimal("-33.34"), Decimal("-33.33"), Decimal("-33.33")]
    assert [p.amount for p in Money(5, "JPY").allocate([1, 0, 1])] == [Decimal(3), Decimal(0), Decimal(2)]
    assert sum(p.amount for p in Money("1000.01", "USD").allocate([7, 11, 13, 17])) == Decimal("1000.01")
    for bad in ([], [0, 0], [1, -1]):
        with pytest.raises(ValueError):
            Money(1, "USD").allocate(bad)


def test_convert_rounds_once():
    r = Rates()
    r.set("EUR", "0.95")
    r.set("JPY", "150")
    r.set("KWD", "0.307")
    # 1.00 EUR is 1.0526.. USD, so 0.32315.. KWD: 0.323. Rounded to cents on the way it is 1.05 USD and 0.322.
    assert r.convert(Money("1.00", "EUR"), "KWD") == Money("0.323", "KWD")
    # 1 JPY is 0.00666.. USD, so 0.002046.. KWD: 0.002. Through 0.01 USD it is 0.003.
    assert r.convert(Money(1, "jpy"), "kwd") == Money("0.002", "KWD")
    assert r.convert(Money("10.00", "USD"), "EUR") == Money("9.50", "EUR")
    assert r.convert(Money("123.45", "EUR"), "EUR") == Money("123.45", "EUR")
    with pytest.raises(KeyError):
        r.convert(Money(1, "USD"), "XAU")
    with pytest.raises(KeyError):
        r.convert(Money(1, "XAU"), "USD")


def test_accounts_contain_only_their_own_subtree():
    j = Journal()
    j.post(txn("a", ("assets:bank", Money(10, "USD")), ("assets:bankfees", Money(5, "USD")),
               ("Assets:Bank:Savings", Money(1, "USD")), ("equity", Money(-16, "USD"))))
    assert j.balance("assets:bank", "USD") == Money(11, "USD")
    assert j.balance("ASSETS", "usd") == Money(16, "USD")
    assert j.balance("assets:ban", "USD") == Money(0, "USD")
    assert j.balance("assets:bank", "EUR") == Money(0, "EUR")


def test_posting_is_idempotent_on_id():
    j = Journal()
    t = txn("t1", ("cash", Money(5, "USD")), ("income", Money(-5, "USD")))
    assert j.post(t) is True
    same = txn("t1", ("Income", Money(-5, "USD")), ("CASH", Money(5, "USD")))
    assert j.post(same) is False
    assert j.balance("cash", "USD") == Money(5, "USD")
    with pytest.raises(DuplicateTransaction):
        j.post(txn("t1", ("cash", Money(6, "USD")), ("income", Money(-6, "USD"))))
    with pytest.raises(DuplicateTransaction):
        j.post(txn("t1", ("cash", Money(5, "USD")), ("income", Money(-5, "USD")), day=2))
    assert j.balance("cash", "USD") == Money(5, "USD")


def test_refused_transactions_change_nothing():
    j = Journal()
    with pytest.raises(ValueError):
        j.post(txn("one", ("cash", Money(5, "USD"))))
    with pytest.raises(ValueError):
        j.post(txn("z", ("cash", Money(0, "USD")), ("b", Money(0, "USD"))))
    with pytest.raises(Unbalanced):
        j.post(txn("mix", ("a", Money(5, "USD")), ("b", Money(-5, "USD")), ("c", Money(1, "EUR")),
                   ("d", Money(-2, "EUR"))))
    # A balanced multi-currency transaction is fine.
    assert j.post(txn("fx", ("a", Money(5, "USD")), ("b", Money(-5, "USD")), ("c", Money(1, "EUR")),
                      ("d", Money(-1, "EUR"))))
    assert j.post(txn("one", ("cash", Money(5, "USD")), ("x", Money(-5, "USD"))))


def test_trial_balance_converts_each_line():
    r = Rates()
    r.set("JPY", "150")
    j = Journal()
    for i in range(3):
        j.post(txn(f"y{i}", ("assets:yen", Money(1, "JPY")), ("equity:yen", Money(-1, "JPY"))))
    j.post(txn("u", ("assets:usd", Money("2.50", "USD")), ("equity:usd", Money("-2.50", "USD"))))
    j.post(txn("w", ("expenses", Money(1, "USD")), ("assets:usd", Money(-1, "USD"))))
    j.post(txn("back", ("assets:usd", Money(-1, "USD")), ("expenses", Money(1, "USD")), day=2))
    j.post(txn("undo", ("expenses", Money(-2, "USD")), ("assets:usd", Money(2, "USD")), day=3))
    rows = trial_balance(j, r, "USD")
    # Each 1 JPY is 0.0066.. -> 0.01 USD, so 0.03; the sum, 3 JPY, would be 0.02.
    assert rows == [("assets:usd", Money("2.50", "USD")), ("assets:yen", Money("0.03", "USD")),
                    ("equity:usd", Money("-2.50", "USD")), ("equity:yen", Money("-0.03", "USD"))]
    assert format_table(rows) == (
        "assets:usd    2.50\n"
        "assets:yen    0.03\n"
        "equity:usd  (2.50)\n"
        "equity:yen  (0.03)\n"
    )
    assert format_table(trial_balance(j, r, "JPY"))[:22] == "assets:usd    375\nasse"
    assert format_table([]) == ""
