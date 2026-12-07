# -*- coding: utf-8 -*-
"""Adapter tests: idempotency (AC2), bounded retry (AC3), timeout enforcement."""
from __future__ import annotations

import threading
import time

import pytest

from invoice_adapter import (
    ErrorCode,
    InvoiceError,
    InvoiceStatus,
    MockInvoiceProvider,
    RetryPolicy,
    RetryingInvoiceAdapter,
)
from invoice_adapter.samples import sample_request


class TestIdempotency:
    def test_same_request_no_issues_once(self, adapter: RetryingInvoiceAdapter, mock: MockInvoiceProvider) -> None:
        req = sample_request("REQ-IDEM-0001")
        first = adapter.issue(req)
        second = adapter.issue(req)
        third = adapter.issue(req)
        assert first.invoice_no == second.invoice_no == third.invoice_no
        assert second.idempotent_replay is True
        assert third.idempotent_replay is True
        assert mock.invoice_count() == 1
        assert mock.issued_count == 1
        assert mock.issue_attempts == 1

    def test_provider_level_is_idempotent_without_adapter(self, mock: MockInvoiceProvider) -> None:
        req = sample_request("REQ-IDEM-0002")
        one = mock.issue(req)
        two = mock.issue(req)
        assert one.invoice_no == two.invoice_no
        assert two.idempotent_replay is True
        assert mock.invoice_count() == 1

    def test_changed_payload_same_request_no_is_rejected(
        self, adapter: RetryingInvoiceAdapter, mock: MockInvoiceProvider
    ) -> None:
        req = sample_request("REQ-IDEM-0003")
        adapter.issue(req)
        changed = req.model_copy(
            update={"lines": [req.lines[0].model_copy(update={"unit_price_cents": 111})] + req.lines[1:]}
        )
        with pytest.raises(InvoiceError) as info:
            adapter.issue(changed)
        assert info.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
        assert mock.invoice_count() == 1

    def test_concurrent_replays_still_issue_once(self, mock: MockInvoiceProvider) -> None:
        req = sample_request("REQ-IDEM-0004")
        results = []
        errors = []
        barrier = threading.Barrier(8)

        def worker() -> None:
            barrier.wait(timeout=5)
            try:
                results.append(mock.issue(req).invoice_no)
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert not errors
        assert len(results) == 8
        assert len(set(results)) == 1
        assert mock.invoice_count() == 1

    def test_different_request_numbers_issue_separately(self, adapter: RetryingInvoiceAdapter) -> None:
        adapter.issue(sample_request("REQ-IDEM-0005"))
        adapter.issue(sample_request("REQ-IDEM-0006"))
        assert adapter.provider.invoice_count() == 2

    def test_replay_returns_same_invoice_after_polling_mode(self) -> None:
        mock = MockInvoiceProvider(polls_until_issued=2)
        adapter = RetryingInvoiceAdapter(mock, policy=RetryPolicy(max_retries=0, call_timeout=1))
        req = sample_request("REQ-IDEM-0007")
        first = adapter.issue(req)
        assert first.status is InvoiceStatus.PROCESSING
        assert first.invoice_no is None
        assert adapter.query(req.request_no).status is InvoiceStatus.PROCESSING
        assert adapter.query(req.request_no).status is InvoiceStatus.PROCESSING
        assert adapter.query(req.request_no).status is InvoiceStatus.ISSUED
        replay = adapter.issue(req)
        assert replay.idempotent_replay is True
        assert mock.invoice_count() == 1


class TestBoundedRetry:
    def test_timeout_retries_three_times_then_fails(self, mock: MockInvoiceProvider, sleeper) -> None:
        policy = RetryPolicy(max_retries=3, backoff_base=0.05, call_timeout=0.2)
        adapter = RetryingInvoiceAdapter(mock, policy=policy, sleeper=sleeper)
        mock.inject("timeout", request_no="REQ-RETRY-0001", times=-1, hang_seconds=2.0)
        started = time.monotonic()
        with pytest.raises(InvoiceError) as info:
            adapter.issue(sample_request("REQ-RETRY-0001"))
        elapsed = time.monotonic() - started
        error = info.value
        assert error.code is ErrorCode.PROVIDER_TIMEOUT
        assert error.code_value == "INVOICE_PROVIDER_TIMEOUT"
        assert error.attempts == 4, "3 retries means 4 calls in total"
        assert mock.issue_attempts == 4
        assert len(sleeper.delays) == 3
        assert elapsed < 3.0, "a broken vendor must not hang the caller"

    def test_backoff_grows_exponentially_and_is_capped(self, mock: MockInvoiceProvider, sleeper) -> None:
        policy = RetryPolicy(max_retries=3, backoff_base=0.05, backoff_factor=2.0, backoff_max=0.3, call_timeout=0.2)
        adapter = RetryingInvoiceAdapter(mock, policy=policy, sleeper=sleeper)
        mock.inject("timeout", request_no="REQ-RETRY-0002", hang_seconds=2.0)
        with pytest.raises(InvoiceError):
            adapter.issue(sample_request("REQ-RETRY-0002"))
        assert sleeper.delays == pytest.approx([0.05, 0.1, 0.2])

    def test_unavailable_is_retried_then_succeeds(self, mock: MockInvoiceProvider, sleeper) -> None:
        adapter = RetryingInvoiceAdapter(
            mock, policy=RetryPolicy(max_retries=3, backoff_base=0.0, call_timeout=1), sleeper=sleeper
        )
        mock.inject("unavailable", request_no="REQ-RETRY-0003", times=2)
        result = adapter.issue(sample_request("REQ-RETRY-0003"))
        assert result.status is InvoiceStatus.ISSUED
        assert mock.issue_attempts == 3
        assert [entry["attempt"] for entry in adapter.call_log] == [1, 2, 3]
        assert [entry["ok"] for entry in adapter.call_log] == [False, False, True]

    def test_business_error_is_not_retried(self, mock: MockInvoiceProvider, sleeper) -> None:
        adapter = RetryingInvoiceAdapter(
            mock, policy=RetryPolicy(max_retries=3, backoff_base=0.0, call_timeout=1), sleeper=sleeper
        )
        mock.inject("tax_id_invalid", request_no="REQ-RETRY-0004")
        with pytest.raises(InvoiceError) as info:
            adapter.issue(sample_request("REQ-RETRY-0004"))
        assert info.value.code is ErrorCode.BUYER_TAX_ID_INVALID
        assert info.value.attempts == 1
        assert mock.issue_attempts == 1
        assert sleeper.delays == []

    def test_three_attempts_total_when_configured_with_two_retries(
        self, mock: MockInvoiceProvider, sleeper
    ) -> None:
        """If a reader counts "3 times" as 3 calls in total, this is the dial."""
        adapter = RetryingInvoiceAdapter(
            mock, policy=RetryPolicy(max_retries=2, backoff_base=0.01, call_timeout=0.2), sleeper=sleeper
        )
        mock.inject("timeout", request_no="REQ-RETRY-0008", hang_seconds=2.0)
        with pytest.raises(InvoiceError) as info:
            adapter.issue(sample_request("REQ-RETRY-0008"))
        assert info.value.attempts == 3
        assert mock.issue_attempts == 3
        assert len(sleeper.delays) == 2

    def test_zero_retries_means_single_call(self, mock: MockInvoiceProvider, sleeper) -> None:
        adapter = RetryingInvoiceAdapter(
            mock, policy=RetryPolicy(max_retries=0, call_timeout=1), sleeper=sleeper
        )
        mock.inject("raise_timeout", request_no="REQ-RETRY-0005")
        with pytest.raises(InvoiceError) as info:
            adapter.issue(sample_request("REQ-RETRY-0005"))
        assert info.value.attempts == 1
        assert sleeper.delays == []

    def test_query_also_retries_with_the_same_budget(self, mock: MockInvoiceProvider, sleeper) -> None:
        adapter = RetryingInvoiceAdapter(
            mock, policy=RetryPolicy(max_retries=3, backoff_base=0.0, call_timeout=1), sleeper=sleeper
        )
        req = sample_request("REQ-RETRY-0006")
        adapter.issue(req)
        mock.inject("raise_timeout", request_no=req.request_no, times=1)
        assert adapter.query(req.request_no).status is InvoiceStatus.ISSUED
        assert [entry["ok"] for entry in adapter.call_log] == [True, False, True]

    def test_download_retries_on_timeout(self, mock: MockInvoiceProvider, sleeper) -> None:
        adapter = RetryingInvoiceAdapter(
            mock, policy=RetryPolicy(max_retries=2, backoff_base=0.0, call_timeout=1), sleeper=sleeper
        )
        req = sample_request("REQ-RETRY-0007")
        issued = adapter.issue(req)
        mock.inject("raise_timeout", request_no=issued.invoice_no, times=1)
        data = adapter.download(issued.invoice_no, "pdf")
        assert data.startswith(b"%PDF-1.7")


class TestPolicyGuards:
    def test_negative_retries_rejected(self) -> None:
        with pytest.raises(ValueError):
            RetryPolicy(max_retries=-1)

    def test_hard_cap_rejected(self) -> None:
        with pytest.raises(ValueError):
            RetryPolicy(max_retries=6)

    def test_zero_timeout_rejected(self) -> None:
        with pytest.raises(ValueError):
            RetryPolicy(call_timeout=0)

    def test_delay_series(self) -> None:
        policy = RetryPolicy(backoff_base=0.1, backoff_factor=3.0, backoff_max=1.0)
        assert [policy.delay_for(index) for index in (1, 2, 3, 4)] == pytest.approx([0.1, 0.3, 0.9, 1.0])

    def test_max_attempts_matches_retries(self) -> None:
        assert RetryPolicy(max_retries=3).max_attempts == 4


class TestAdapterValidation:
    def test_invalid_request_fails_before_the_vendor(self, mock: MockInvoiceProvider) -> None:
        adapter = RetryingInvoiceAdapter(mock, policy=RetryPolicy(max_retries=3))
        req = sample_request("REQ-VAL-0001")
        broken = req.model_copy(update={"lines": [req.lines[0].model_copy(update={"tax_cents": 7})]})
        with pytest.raises(InvoiceError) as info:
            adapter.issue(broken)
        assert info.value.code is ErrorCode.LINE_TAX_MISMATCH
        assert mock.issue_attempts == 0

    def test_red_flush_requires_reason(self, mock: MockInvoiceProvider) -> None:
        adapter = RetryingInvoiceAdapter(mock, policy=RetryPolicy(max_retries=0))
        with pytest.raises(InvoiceError) as info:
            adapter.red_flush("MOCK00000000000000", " ")
        assert info.value.code is ErrorCode.VALIDATION_ERROR

    def test_call_log_is_capped(self, mock: MockInvoiceProvider) -> None:
        adapter = RetryingInvoiceAdapter(mock, policy=RetryPolicy(max_retries=0), call_log_limit=3)
        for index in range(5):
            adapter.issue(sample_request("REQ-LOG-%04d" % index))
        assert len(adapter.call_log) <= 3
