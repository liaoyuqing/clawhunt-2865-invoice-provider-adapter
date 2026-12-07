# -*- coding: utf-8 -*-
"""Negative controls and boundary conditions.

Each case here is a deliberate attempt to break the adapter. They exist so the
green suite means something: if the guard is removed, one of these turns red.
"""
from __future__ import annotations

import copy
import threading
from decimal import Decimal

import pytest

from invoice_adapter import (
    BuyerInfo,
    ErrorCode,
    InvoiceError,
    InvoiceLine,
    InvoiceStatus,
    InvoiceType,
    IssueRequest,
    MockInvoiceProvider,
    ReceiveMethod,
    RetryPolicy,
    RetryingInvoiceAdapter,
    build_adapter,
    compute_line_amount,
    compute_line_tax,
)
from invoice_adapter.samples import make_tax_id, sample_request


class TestBoundaryAmounts:
    def test_large_amount_does_not_overflow(self) -> None:
        line = InvoiceLine(
            item_name="大额",
            tax_code="3040801010000000000",
            quantity=Decimal("1"),
            unit_price_cents=99_999_999_999,
            tax_rate=Decimal("0.13"),
        )
        # 99999999999 x 0.13 = 12999999999.87 -> 13000000000
        assert line.resolved_tax_cents() == 13_000_000_000

    def test_smallest_positive_tax_rounds_to_zero(self) -> None:
        assert compute_line_tax(1, Decimal("0.03")) == 0

    def test_one_cent_above_half_rounds_up(self) -> None:
        # 50 x 0.01 = 0.5 -> 1 ; 49 x 0.01 = 0.49 -> 0
        assert compute_line_tax(50, Decimal("0.01")) == 1
        assert compute_line_tax(49, Decimal("0.01")) == 0

    def test_fractional_quantity_over_six_places_rejected(self) -> None:
        with pytest.raises(Exception):
            InvoiceLine(
                item_name="x",
                tax_code="3040801010000000000",
                quantity=Decimal("1.1234567"),
                unit_price_cents=100,
                tax_rate=Decimal("0.06"),
            )

    def test_zero_unit_price_with_tax_is_fine(self) -> None:
        line = InvoiceLine(
            item_name="赠送",
            tax_code="3040801010000000000",
            quantity=Decimal("1"),
            unit_price_cents=0,
            tax_rate=Decimal("0.13"),
        )
        assert line.resolved_amount_cents() == 0
        assert line.resolved_tax_cents() == 0


class TestMutabilityGuards:
    def test_models_are_frozen(self) -> None:
        req = sample_request("REQ-NEG-0001")
        with pytest.raises(Exception):
            req.request_no = "CHANGED"  # type: ignore[misc]

    def test_extra_fields_are_rejected(self) -> None:
        payload = sample_request("REQ-NEG-0002").model_dump(mode="json")
        payload["unexpected_field"] = "boom"
        with pytest.raises(Exception):
            IssueRequest.model_validate(payload)

    def test_copy_does_not_mutate_the_original(self) -> None:
        req = sample_request("REQ-NEG-0003")
        clone = copy.deepcopy(req)
        clone.lines[0].__dict__  # touch the copy
        assert req.lines[0].item_name == clone.lines[0].item_name


class TestBuyerBlockEdges:
    def test_special_invoice_missing_only_address(self) -> None:
        buyer = BuyerInfo(
            name="样例企业乙",
            tax_id=make_tax_id("91350211M000ABCDE"),
            phone="0000-0000000",
            bank_name="样例银行",
            bank_account="6222000000000001",
        )
        req = IssueRequest(
            request_no="REQ-NEG-0101",
            invoice_type=InvoiceType.DIGITAL_SPECIAL,
            buyer=buyer,
            lines=sample_request("REQ-NEG-0102").lines,
        )
        from invoice_adapter import validate_issue_request

        with pytest.raises(InvoiceError) as info:
            validate_issue_request(req)
        assert info.value.details["missing"] == ["address"]

    def test_general_invoice_needs_no_bank_block(self) -> None:
        req = sample_request("REQ-NEG-0103", complete_buyer=False)
        assert req.buyer.bank_account is None
        assert req.totals_cents()["tax_total_cents"] > 0

    def test_receiver_present_but_method_download_is_ignored(self) -> None:
        req = sample_request("REQ-NEG-0104").model_copy(update={"receiver": "x@example.invalid"})
        assert req.receive is ReceiveMethod.DOWNLOAD


class TestIdempotencyEdges:
    def test_conflict_detected_even_when_provider_is_fresh(self) -> None:
        mock = MockInvoiceProvider()
        adapter = RetryingInvoiceAdapter(mock, policy=RetryPolicy(max_retries=0))
        req = sample_request("REQ-NEG-0201")
        adapter.issue(req)
        # A second adapter over the same provider must still see one invoice.
        adapter2 = RetryingInvoiceAdapter(mock, policy=RetryPolicy(max_retries=0))
        replay = adapter2.issue(req)
        assert replay.invoice_no is not None
        assert mock.invoice_count() == 1

    def test_cache_holds_processing_result(self) -> None:
        mock = MockInvoiceProvider(polls_until_issued=3)
        adapter = RetryingInvoiceAdapter(mock, policy=RetryPolicy(max_retries=0))
        req = sample_request("REQ-NEG-0202")
        first = adapter.issue(req)
        assert first.status is InvoiceStatus.PROCESSING
        replay = adapter.issue(req)
        assert replay.status is InvoiceStatus.PROCESSING
        assert replay.invoice_no is None

    def test_stress_many_request_numbers_single_invoice_each(self) -> None:
        mock = MockInvoiceProvider()
        for index in range(200):
            mock.issue(sample_request("REQ-STRESS-%04d" % index))
        assert mock.invoice_count() == 200

    def test_parallel_distinct_requests_are_all_issued(self) -> None:
        mock = MockInvoiceProvider()
        errors = []

        def worker(index: int) -> None:
            try:
                mock.issue(sample_request("REQ-PAR-%04d" % index))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(index,)) for index in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert not errors
        assert mock.invoice_count() == 16


class TestConfigEdges:
    def test_blank_provider_falls_back_to_mock(self) -> None:
        adapter = build_adapter(env={"INVOICE_PROVIDER": "   "}, sleeper=lambda _: None)
        assert isinstance(adapter.provider, MockInvoiceProvider)

    def test_bad_retry_env_is_not_silently_clamped(self) -> None:
        with pytest.raises(ValueError):
            build_adapter(env={"INVOICE_PROVIDER": "mock", "INVOICE_MAX_RETRIES": "99"}, sleeper=lambda _: None)

    def test_http_without_token_is_config_error(self) -> None:
        with pytest.raises(InvoiceError) as info:
            build_adapter(env={"INVOICE_PROVIDER": "http", "INVOICE_BASE_URL": "https://vendor.example.invalid"})
        assert info.value.code is ErrorCode.CONFIG_ERROR


class TestErrorShape:
    def test_error_serialises_cleanly(self) -> None:
        error = InvoiceError(
            ErrorCode.BUYER_TAX_ID_INVALID,
            "bad",
            details={"field": "buyer.tax_id"},
            attempts=1,
        )
        payload = error.to_dict()
        assert payload == {
            "code": "INVOICE_BUYER_TAX_ID_INVALID",
            "message": "bad",
            "details": {"field": "buyer.tax_id"},
            "attempts": 1,
        }

    def test_retryable_flag_derives_from_code(self) -> None:
        assert InvoiceError(ErrorCode.PROVIDER_TIMEOUT, "t").retryable is True
        assert InvoiceError(ErrorCode.BUYER_TAX_ID_INVALID, "b").retryable is False

    def test_str_contains_the_code(self) -> None:
        assert "INVOICE_NOT_FOUND" in str(InvoiceError(ErrorCode.INVOICE_NOT_FOUND, "gone"))
