# -*- coding: utf-8 -*-
"""AC4: ten detail lines, tax compared cent by cent against hand computed values.

The expected column is hard-coded from the formula
    amount = round_half_up(quantity x unit_price)
    tax    = round_half_up(amount x rate)
and is independent of the implementation's rounding helper.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from invoice_adapter import IssueRequest, MockInvoiceProvider, compute_line_amount, compute_line_tax
from invoice_adapter.samples import ROUNDING_CASES, ROUNDING_EXPECTED, sample_buyer


def _build(name, code, quantity, price, rate):
    from invoice_adapter import InvoiceLine

    return InvoiceLine(
        item_name=name,
        tax_code=code,
        quantity=quantity,
        unit_price_cents=price,
        tax_rate=rate,
    )


class TestTenLineRounding:
    def test_case_table_has_ten_rows(self) -> None:
        assert len(ROUNDING_CASES) == 10
        assert len(ROUNDING_EXPECTED) == 10

    @pytest.mark.parametrize(
        "index,expected",
        list(enumerate(ROUNDING_EXPECTED)),
        ids=["line%02d" % index for index in range(10)],
    )
    def test_each_line_tax_is_exact(self, index: int, expected: int) -> None:
        name, code, quantity, price, rate = ROUNDING_CASES[index]
        line = _build(name, code, quantity, price, rate)
        amount = compute_line_amount(quantity, price)
        assert line.resolved_amount_cents() == amount
        assert line.resolved_tax_cents() == expected, (
            "line %d (%s): amount %d x rate %s -> expected %d cents"
            % (index + 1, name, amount, rate, expected)
        )

    def test_request_totals_equal_sum_of_expected(self) -> None:
        lines = [_build(*case) for case in ROUNDING_CASES]
        req = IssueRequest(request_no="REQ-AC4-0001", buyer=sample_buyer(), lines=lines)
        totals = req.totals_cents()
        assert totals["tax_total_cents"] == sum(ROUNDING_EXPECTED)
        assert totals["amount_total_cents"] == sum(compute_line_amount(c[2], c[3]) for c in ROUNDING_CASES)

    def test_provider_stores_the_same_tax_values(self) -> None:
        mock = MockInvoiceProvider()
        lines = [_build(*case) for case in ROUNDING_CASES]
        req = IssueRequest(request_no="REQ-AC4-0002", buyer=sample_buyer(), lines=lines)
        mock.issue(req)
        record = mock.record_for(req.request_no)
        assert [int(line["tax_cents"]) for line in record.lines] == ROUNDING_EXPECTED

    def test_independent_formula_matches(self) -> None:
        """Recompute with Decimal + quantize, without using the adapter helper."""
        for name, code, quantity, price, rate in ROUNDING_CASES:
            amount = int((Decimal(quantity) * Decimal(price)).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
            tax = int((Decimal(amount) * Decimal(rate)).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
            assert compute_line_tax(amount, rate) == tax, name

    def test_rationale_of_each_expected_value(self, capsys) -> None:
        """Print the per line derivation so the evidence log is self checking."""
        print("line | amount | rate  | exact tax | rounded")
        for index, (case, expected) in enumerate(zip(ROUNDING_CASES, ROUNDING_EXPECTED), start=1):
            name, code, quantity, price, rate = case
            amount = compute_line_amount(quantity, price)
            exact = Decimal(amount) * Decimal(rate)
            print("%4d | %6d | %5s | %9s | %7d" % (index, amount, rate, exact, expected))
        out = capsys.readouterr().out
        assert "line | amount" in out
        assert out.count("\n") == 11
