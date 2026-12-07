# -*- coding: utf-8 -*-
"""Money helpers. Every amount is an integer number of cents (分).

Rounding rule for this order: half-up to the cent, applied **per line**.
The invoice total tax is the sum of the rounded line taxes; the total is never
rounded a second time (that is how 数电发票 line/total tax is reconciled).
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Tuple

CENT = Decimal("1")
RATE_PLACES = Decimal("0.0001")
QTY_PLACES = Decimal("0.000001")


def to_decimal(value: object) -> Decimal:
    """Convert int/float/str/Decimal to Decimal without binary float noise."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):  # bool is an int subclass; reject it explicitly
        raise TypeError("boolean is not a valid amount")
    if isinstance(value, float):
        return Decimal(str(value))
    return Decimal(str(value))


def round_cents(value: Decimal) -> int:
    """Round a Decimal amount of cents to an int, half-up."""
    return int(value.quantize(CENT, rounding=ROUND_HALF_UP))


def compute_line_amount(quantity: Decimal, unit_price_cents: int) -> int:
    """Line amount (分) = quantity * unit price (分), half-up to the cent."""
    return round_cents(to_decimal(quantity) * Decimal(int(unit_price_cents)))


def compute_line_tax(amount_cents: int, tax_rate: Decimal) -> int:
    """Line tax (分) = amount (分) * rate, half-up to the cent."""
    if amount_cents < 0:
        raise ValueError("amount_cents must be non-negative")
    rate = to_decimal(tax_rate)
    if rate < 0 or rate > 1:
        raise ValueError("tax_rate must be within [0, 1]")
    return round_cents(Decimal(int(amount_cents)) * rate)


def sum_tax(lines: Iterable[Tuple[int, Decimal]]) -> int:
    """Sum of per-line rounded taxes for (amount_cents, rate) pairs."""
    return sum(compute_line_tax(amount, rate) for amount, rate in lines)
