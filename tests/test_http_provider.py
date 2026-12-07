# -*- coding: utf-8 -*-
"""HttpInvoiceProvider tests against an httpx.MockTransport vendor.

No network access: every request is answered by an in-process transport, which
is exactly how a vendor sandbox should be stubbed in CI.
"""
from __future__ import annotations

import httpx
import pytest

from invoice_adapter import ErrorCode, HttpInvoiceProvider, InvoiceError, InvoiceStatus
from invoice_adapter.samples import sample_request


def _provider(handler, *, timeout: float = 2.0) -> HttpInvoiceProvider:
    return HttpInvoiceProvider(
        base_url="https://vendor.example.invalid",
        token="dummy-token",
        timeout=timeout,
        transport=httpx.MockTransport(handler),
    )


class TestIssueOverHttp:
    def test_issue_parses_acceptance(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.method == "POST"
            assert request.url.path == "/v1/invoices"
            body = request.read()
            assert b"request_no" in body
            return httpx.Response(
                200,
                json={
                    "request_no": "REQ-HTTP-0001",
                    "status": "issued",
                    "accepted_at": "2026-12-07T10:00:00+00:00",
                    "invoice_no": "25990000000000000001",
                    "issue_date": "2026-12-07",
                    "pdf_url": "https://vendor.example.invalid/f/1.pdf",
                    "ofd_url": "https://vendor.example.invalid/f/1.ofd",
                },
            )

        with _provider(handler) as provider:
            result = provider.issue(sample_request("REQ-HTTP-0001"))
        assert result.status is InvoiceStatus.ISSUED
        assert result.invoice_no == "25990000000000000001"
        assert result.pdf_url.endswith(".pdf")

    def test_vendor_business_error_is_mapped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(422, json={"code": "TAX_ID_INVALID", "message": "纳税人识别号不合法"})

        with _provider(handler) as provider:
            with pytest.raises(InvoiceError) as info:
                provider.issue(sample_request("REQ-HTTP-0002"))
        assert info.value.code is ErrorCode.VALIDATION_ERROR
        assert info.value.details["http_status"] == 422
        assert info.value.details["vendor_code"] == "TAX_ID_INVALID"

    def test_503_is_retryable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"message": "maintenance"})

        with _provider(handler) as provider:
            with pytest.raises(InvoiceError) as info:
                provider.issue(sample_request("REQ-HTTP-0003"))
        assert info.value.code is ErrorCode.PROVIDER_UNAVAILABLE
        assert info.value.retryable is True

    def test_timeout_is_retryable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("boom", request=request)

        with _provider(handler) as provider:
            with pytest.raises(InvoiceError) as info:
                provider.query("REQ-HTTP-0004")
        assert info.value.code is ErrorCode.PROVIDER_TIMEOUT
        assert "deadline" in info.value.message or "answer" in info.value.message

    def test_non_json_body_is_unavailable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>gateway</html>")

        with _provider(handler) as provider:
            with pytest.raises(InvoiceError) as info:
                provider.query("REQ-HTTP-0005")
        assert info.value.code is ErrorCode.PROVIDER_UNAVAILABLE


class TestQueryRedFlushDownload:
    def test_query_maps_status(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/invoices/REQ-HTTP-0101"
            return httpx.Response(
                200,
                json={
                    "request_no": "REQ-HTTP-0101",
                    "status": "processing",
                    "query_count": 2,
                },
            )

        with _provider(handler) as provider:
            result = provider.query("REQ-HTTP-0101")
        assert result.status is InvoiceStatus.PROCESSING
        assert result.query_count == 2
        assert result.invoice_no is None

    def test_red_flush_posts_reason(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/invoices/25990000000000000001/red-flush"
            assert b"reason" in request.read()
            return httpx.Response(
                200,
                json={
                    "request_no": "REQ-HTTP-0102",
                    "invoice_no": "25990000000000000001",
                    "red_invoice_no": "25990000000000000002",
                    "status": "issued",
                    "reason": "amount correction",
                    "applied_at": "2026-12-07T11:00:00+00:00",
                },
            )

        with _provider(handler) as provider:
            result = provider.red_flush("25990000000000000001", "amount correction")
        assert result.red_invoice_no.endswith("02")

    def test_download_returns_bytes(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.params["format"] == "ofd"
            assert request.url.path == "/v1/invoices/25990000000000000001/file"
            return httpx.Response(200, content=b"PK\x03\x04fakeofd")

        with _provider(handler) as provider:
            data = provider.download("25990000000000000001", "ofd")
        assert data.startswith(b"PK")

    def test_download_rejects_unknown_format_without_a_call(self) -> None:
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url)
            return httpx.Response(200, content=b"")

        with _provider(handler) as provider:
            with pytest.raises(InvoiceError) as info:
                provider.download("25990000000000000001", "xml")
        assert info.value.code is ErrorCode.FORMAT_UNSUPPORTED
        assert calls == []

    def test_404_maps_to_request_not_found(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"message": "no such request"})

        with _provider(handler) as provider:
            with pytest.raises(InvoiceError) as info:
                provider.query("REQ-HTTP-0103")
        assert info.value.code is ErrorCode.REQUEST_NOT_FOUND
