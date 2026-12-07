# -*- coding: utf-8 -*-
"""Request model tests: shape rules and semantic validation."""
from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from invoice_adapter import (
    BuyerInfo,
    ErrorCode,
    InvoiceError,
    InvoiceLine,
    InvoiceType,
    IssueRequest,
    ReceiveMethod,
    validate_issue_request,
)
from invoice_adapter.samples import make_tax_id, sample_buyer, sample_lines, sample_request
from invoice_adapter.validation import uscc_check_char, validate_tax_id


class TestTaxId:
    def test_known_good_code_passes(self) -> None:
        assert validate_tax_id(make_tax_id("91350211M000ABCDE"))

    def test_lowercase_is_normalised(self) -> None:
        value = make_tax_id("91350211M000ABCDE")
        assert validate_tax_id(value.lower()) == value

    def test_wrong_length_rejected(self) -> None:
        with pytest.raises(InvoiceError) as info:
            validate_tax_id("91350211M000ABCD")
        assert info.value.code is ErrorCode.BUYER_TAX_ID_INVALID
        assert info.value.details["length"] == 16

    def test_bad_checksum_rejected(self) -> None:
        value = make_tax_id("91350211M000ABCDE")
        broken = value[:-1] + ("0" if value[-1] != "0" else "1")
        with pytest.raises(InvoiceError) as info:
            validate_tax_id(broken)
        assert info.value.code is ErrorCode.BUYER_TAX_ID_INVALID
        assert "checksum" in info.value.message

    def test_illegal_character_rejected(self) -> None:
        with pytest.raises(InvoiceError) as info:
            validate_tax_id("91350211M000ABCDEI")  # I is not in the alphabet
        assert info.value.details["invalid_chars"] == ["I"]

    def test_checksum_is_deterministic(self) -> None:
        body = "91350211M000ABCDE"
        assert uscc_check_char(body) == uscc_check_char(body)
        assert uscc_check_char(body) in "0123456789ABCDEFGHJKLMNPQRTUWXY"


class TestLineModel:
    def test_amount_is_derived_when_omitted(self) -> None:
        line = InvoiceLine(
            item_name="会员服务",
            tax_code="3040801010000000000",
            quantity=Decimal("2"),
            unit_price_cents=12550,
            tax_rate=Decimal("0.06"),
        )
        assert line.resolved_amount_cents() == 25100
        assert line.resolved_tax_cents() == 1506

    def test_matching_amount_and_tax_accepted(self) -> None:
        line = InvoiceLine(
            item_name="会员服务",
            tax_code="3040801010000000000",
            quantity=Decimal("2"),
            unit_price_cents=12550,
            amount_cents=25100,
            tax_rate=Decimal("0.06"),
            tax_cents=1506,
        )
        validate_issue_request(
            IssueRequest(request_no="REQ-0001-OK", buyer=sample_buyer(), lines=[line])
        )

    def test_wrong_amount_rejected(self) -> None:
        req = sample_request("REQ-0002-BAD")
        bad_line = req.lines[0].model_copy(update={"amount_cents": 1})
        broken = req.model_copy(update={"lines": [bad_line]})
        with pytest.raises(InvoiceError) as info:
            validate_issue_request(broken)
        assert info.value.code is ErrorCode.LINE_INVALID
        assert info.value.details["expected"] == 33333

    def test_wrong_tax_rejected(self) -> None:
        req = sample_request("REQ-0003-BAD")
        bad_line = req.lines[0].model_copy(update={"tax_cents": 1})
        broken = req.model_copy(update={"lines": [bad_line]})
        with pytest.raises(InvoiceError) as info:
            validate_issue_request(broken)
        assert info.value.code is ErrorCode.LINE_TAX_MISMATCH
        assert info.value.details["expected"] == 2000

    def test_negative_quantity_rejected_by_model(self) -> None:
        with pytest.raises(ValidationError):
            InvoiceLine(
                item_name="x",
                tax_code="3040801010000000000",
                quantity=Decimal("-1"),
                unit_price_cents=100,
                tax_rate=Decimal("0.06"),
            )

    def test_bad_tax_code_rejected_by_model(self) -> None:
        with pytest.raises(ValidationError):
            InvoiceLine(
                item_name="x",
                tax_code="ABC",
                quantity=Decimal("1"),
                unit_price_cents=100,
                tax_rate=Decimal("0.06"),
            )


class TestRequestModel:
    def test_request_no_pattern_enforced(self) -> None:
        with pytest.raises(ValidationError):
            IssueRequest(request_no="short", buyer=sample_buyer(), lines=sample_lines())

    def test_empty_lines_rejected(self) -> None:
        with pytest.raises(ValidationError):
            IssueRequest(request_no="REQ-EMPTY-01", buyer=sample_buyer(), lines=[])

    def test_special_invoice_requires_full_buyer_block(self) -> None:
        req = sample_request("REQ-0004-SP", invoice_type=InvoiceType.DIGITAL_SPECIAL, complete_buyer=False)
        with pytest.raises(InvoiceError) as info:
            validate_issue_request(req)
        assert info.value.code is ErrorCode.BUYER_INFO_REQUIRED
        assert set(info.value.details["missing"]) == {"address", "phone", "bank_name", "bank_account"}

    def test_special_invoice_with_full_block_passes(self) -> None:
        req = sample_request("REQ-0005-SP", invoice_type=InvoiceType.DIGITAL_SPECIAL)
        assert validate_issue_request(req) is req

    def test_email_delivery_requires_receiver(self) -> None:
        req = sample_request("REQ-0006-MAIL").model_copy(
            update={"receive": ReceiveMethod.EMAIL, "receiver": None}
        )
        with pytest.raises(InvoiceError) as info:
            validate_issue_request(req)
        assert info.value.code is ErrorCode.VALIDATION_ERROR

    def test_fingerprint_ignores_receiver_but_tracks_amounts(self) -> None:
        base = sample_request("REQ-0007-FP")
        same = base.model_copy(update={"receiver": "someone@example.invalid"})
        assert base.fingerprint() == same.fingerprint()
        changed = base.model_copy(
            update={"lines": [base.lines[0].model_copy(update={"unit_price_cents": 33334})] + base.lines[1:]}
        )
        assert base.fingerprint() != changed.fingerprint()

    def test_totals_use_resolved_lines(self) -> None:
        totals = sample_request("REQ-0008-TOT").totals_cents()
        assert totals["amount_total_cents"] == sum(line.resolved_amount_cents() for line in sample_lines())
        assert totals["tax_total_cents"] == sum(line.resolved_tax_cents() for line in sample_lines())

    def test_bank_account_must_be_digits(self) -> None:
        with pytest.raises(ValidationError):
            BuyerInfo(name="样例企业", tax_id=make_tax_id("91350211M000ABCDE"), bank_account="62-22")
