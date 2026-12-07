# -*- coding: utf-8 -*-
"""Money / rounding unit tests (supports AC4)."""
from __future__ import annotations

from decimal import Decimal

import pytest

from invoice_adapter import compute_line_amount, compute_line_tax, round_cents, sum_tax
from invoice_adapter.tax import to_decimal


class TestRoundCents:
    def test_exact_value_is_unchanged(self) -> None:
        assert round_cents(Decimal("1234")) == 1234

    def test_half_up_rounds_away_from_zero_on_tie(self) -> None:
        assert round_cents(Decimal("0.5")) == 1
        assert round_cents(Decimal("1.5")) == 2
        assert round_cents(Decimal("2.5")) == 3

    def test_just_below_half_rounds_down(self) -> None:
        assert round_cents(Decimal("0.4999")) == 0

    def test_just_above_half_rounds_up(self) -> None:
        assert round_cents(Decimal("0.5001")) == 1

    def test_negative_values_round_away_from_zero(self) -> None:
        assert round_cents(Decimal("-2.5")) == -3
        assert round_cents(Decimal("-0.4")) == 0


class TestLineAmount:
    def test_integer_quantity(self) -> None:
        assert compute_line_amount(Decimal("2"), 12550) == 25100

    def test_fractional_quantity_rounds_half_up(self) -> None:
        # 3.5 x 12.80 = 44.80 exactly
        assert compute_line_amount(Decimal("3.5"), 12800) == 44800
        # 0.5 x 3 = 1.5 -> 2
        assert compute_line_amount(Decimal("0.5"), 3) == 2

    def test_zero_unit_price(self) -> None:
        assert compute_line_amount(Decimal("4"), 0) == 0


class TestLineTax:
    def test_simple_six_percent(self) -> None:
        assert compute_line_tax(10000, Decimal("0.06")) == 600

    def test_rounds_half_up_at_the_cent(self) -> None:
        # 0.13 x 1 = 0.13 cent -> 0
        assert compute_line_tax(1, Decimal("0.13")) == 0
        # 54960 x 0.06 = 3297.6 -> 3298
        assert compute_line_tax(54960, Decimal("0.06")) == 3298

    def test_zero_rate(self) -> None:
        assert compute_line_tax(99999, Decimal("0")) == 0

    def test_full_rate(self) -> None:
        assert compute_line_tax(99999, Decimal("1")) == 99999

    def test_negative_amount_rejected(self) -> None:
        with pytest.raises(ValueError):
            compute_line_tax(-1, Decimal("0.06"))

    def test_rate_out_of_range_rejected(self) -> None:
        with pytest.raises(ValueError):
            compute_line_tax(100, Decimal("1.01"))
        with pytest.raises(ValueError):
            compute_line_tax(100, Decimal("-0.01"))

    def test_float_input_does_not_drift(self) -> None:
        # 0.1 + 0.2 style noise must not leak in: str() based conversion
        assert compute_line_tax(33333, to_decimal(0.06)) == 2000


class TestSumTax:
    def test_sum_is_per_line_then_added(self) -> None:
        # Two lines of 0.13 cent each: 0 + 0 = 0, not round(0.26) = 0 either,
        # but the important part is that we never round the aggregate twice.
        assert sum_tax([(1, Decimal("0.13")), (1, Decimal("0.13"))]) == 0
        assert sum_tax([(100, Decimal("0.06")), (100, Decimal("0.06"))]) == 12
