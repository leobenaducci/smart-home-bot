# ledger

A small double-entry ledger. This file is the specification: where the code
and this file disagree, this file is right.

## Money (`ledger/money.py`)

`Money(amount, currency)` holds a `Decimal` amount in a currency, always
rounded to the currency's minor unit: 2 decimal places, except JPY and CLP
(0) and KWD and BHD (3). Currency codes are upper-cased on the way in.

- **Rounding is half away from zero**: 0.125 USD is 0.13, -0.125 is -0.13,
  2.5 JPY is 3. Every rounding in this package rounds this way.
- `amount` may be an `int`, a `str` or a `Decimal` -- taken exactly -- or a
  `float`, which is read from its shortest decimal form (`repr`): 2.675 is
  2.68, even though the binary double nearest 2.675 is a little below it.
- `+` and `-` between two Money of the same currency; between different
  currencies they raise `CurrencyMismatch`. `-m` negates. `m * n` takes an
  int or a Decimal and rounds the product. Money compares equal when currency
  and amount are equal.
- `allocate(ratios)` splits the amount into one Money per ratio, in
  proportion, with the parts summing to the amount exactly. Each part is
  first the proportional share rounded **toward zero** to the minor unit;
  the minor units left over go one each to the parts that lost the most to
  that rounding, and among equal losses to the earlier part. Ratios are
  non-negative ints or Decimals, not all zero; anything else is a ValueError.

## Rates (`ledger/rates.py`)

`Rates` holds, for each currency, how many units of it one USD buys
(`rates.set("EUR", "0.92")`; USD is always 1). `convert(money, to)` is
`amount / per_usd[from] * per_usd[to]`, computed exactly (Decimal, at least
28 digits) and **rounded once**, at the end, to `to`'s minor unit. Converting
to the same currency returns the money unchanged. An unknown currency is a
`KeyError`.

## Accounts and the journal (`ledger/journal.py`, `ledger/accounts.py`)

An account is a colon-separated path, compared case-insensitively and
stored lower-case: `Assets:Bank` and `assets:bank` are one account.
An account contains exactly itself and the paths that start with its own
path followed by a colon: `assets` contains `assets:bank` and
`assets:bank:savings`, and `assets:bank` does not contain `assets:bankfees`.

A transaction has an `id`, a `date` and two or more lines `(account, Money)`.
`Journal.post(txn)`:

- refuses (`Unbalanced`) a transaction whose lines do not sum to zero **in
  each currency separately**: 10 EUR against -10 USD is not balanced, and
  neither are lines that net to zero only after conversion;
- refuses (`ValueError`) fewer than two lines or a zero-amount line;
- is idempotent on `id`: posting the same id again with the same date and
  the same lines (in any order) does nothing and returns `False`; the same id
  with anything different raises `DuplicateTransaction`; a new id returns
  `True`. A refused transaction changes nothing.

`Journal.balance(account, currency)` is the sum of every line, in that
currency, on that account or any account it contains, as Money.

## Reports (`ledger/report.py`)

`trial_balance(journal, rates, currency)` lists every account that has a
line, sorted by account name, with its own lines' total converted to
`currency` -- each line converted on its own and the results added -- and
leaves out accounts whose total is zero. `format_table(rows)` writes one line
per row: the account left-aligned and padded to the longest name, two
spaces, then the amount right-aligned to the widest amount, with thousands
separators and exactly the currency's decimal places, negative amounts in
parentheses -- `1,234.50`, `(12.00)` -- and no currency code.
