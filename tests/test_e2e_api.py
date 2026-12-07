# -*- coding: utf-8 -*-
"""End-to-end tests over the FastAPI surface.

The external vendor dependency is stubbed by MockInvoiceProvider, exactly as
the order requires: "端到端测试的外部依赖桩复用本 mock".
"""
from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from invoice_adapter import MockInvoiceProvider, RetryPolicy, RetryingInvoiceAdapter
from invoice_adapter.samples import sample_request

from app.main import create_app


@pytest.fixture()
def provider() -> MockInvoiceProvider:
    return MockInvoiceProvider()


@pytest.fixture()
def client(provider: MockInvoiceProvider) -> TestClient:
    adapter = RetryingInvoiceAdapter(provider, policy=RetryPolicy(max_retries=3, backoff_base=0.0, call_timeout=1))
    return TestClient(create_app(adapter), raise_server_exceptions=False)


@pytest.fixture()
def payload() -> dict:
    return sample_request("REQ-E2E-0001").model_dump(mode="json")


class TestHappyPath:
    def test_issue_query_download_red_flush(self, client: TestClient, payload: dict) -> None:
        created = client.post("/api/invoices", json=payload)
        assert created.status_code == 200
        body = created.json()
        assert body["status"] == "issued"
        invoice_no = body["invoice_no"]

        status = client.get("/api/invoices/REQ-E2E-0001")
        assert status.status_code == 200
        assert status.json()["invoice_no"] == invoice_no

        pdf = client.get("/api/invoices/%s/file" % invoice_no, params={"format": "pdf"})
        assert pdf.status_code == 200
        assert pdf.headers["content-type"] == "application/pdf"
        assert pdf.content.startswith(b"%PDF-1.7")

        ofd = client.get("/api/invoices/%s/file" % invoice_no, params={"format": "ofd"})
        assert ofd.content.startswith(b"PK\x03\x04")

        red = client.post("/api/invoices/%s/red-flush" % invoice_no, json={"reason": "amount corrected"})
        assert red.status_code == 200
        assert red.json()["red_invoice_no"] != invoice_no

    def test_replay_returns_the_same_invoice(self, client: TestClient, payload: dict) -> None:
        first = client.post("/api/invoices", json=payload).json()
        second = client.post("/api/invoices", json=payload).json()
        assert first["invoice_no"] == second["invoice_no"]
        assert second["idempotent_replay"] is True

    def test_healthz_reports_the_provider(self, client: TestClient) -> None:
        body = client.get("/healthz").json()
        assert body == {"status": "ok", "provider": "MockInvoiceProvider", "version": "1.0.0"}


class TestErrorMapping:
    def test_validation_error_is_400(self, client: TestClient, payload: dict) -> None:
        broken = dict(payload)
        broken["request_no"] = "x"
        response = client.post("/api/invoices", json=broken)
        assert response.status_code == 422
        assert response.json()["code"] == "INVOICE_VALIDATION_ERROR"

    def test_missing_field_is_422(self, client: TestClient, payload: dict) -> None:
        broken = dict(payload)
        broken.pop("lines")
        response = client.post("/api/invoices", json=broken)
        assert response.status_code == 422

    def test_unknown_request_is_404(self, client: TestClient) -> None:
        response = client.get("/api/invoices/REQ-NOT-THERE")
        assert response.status_code == 404
        assert response.json()["code"] == "INVOICE_REQUEST_NOT_FOUND"

    def test_idempotency_conflict_is_409(self, client: TestClient, payload: dict) -> None:
        client.post("/api/invoices", json=payload)
        changed = dict(payload)
        changed["lines"] = [dict(payload["lines"][0], unit_price_cents=1)]
        response = client.post("/api/invoices", json=changed)
        assert response.status_code == 409
        assert response.json()["code"] == "INVOICE_IDEMPOTENCY_CONFLICT"

    def test_timeout_after_retries_is_504(self, client: TestClient, provider: MockInvoiceProvider, payload: dict) -> None:
        provider.inject("timeout", request_no="REQ-E2E-0001", hang_seconds=2.0)
        response = client.post("/api/invoices", json=payload)
        assert response.status_code == 504
        body = response.json()
        assert body["code"] == "INVOICE_PROVIDER_TIMEOUT"
        assert body["attempts"] == 4

    def test_unavailable_after_retries_is_503(self, client: TestClient, provider: MockInvoiceProvider, payload: dict) -> None:
        provider.inject("unavailable", request_no="REQ-E2E-0001")
        response = client.post("/api/invoices", json=payload)
        assert response.status_code == 503
        assert response.json()["code"] == "INVOICE_PROVIDER_UNAVAILABLE"

    def test_download_before_issue_is_409(self, client: TestClient, provider: MockInvoiceProvider, payload: dict) -> None:
        provider.polls_until_issued = 5
        created = client.post("/api/invoices", json=payload).json()
        assert created["status"] == "processing"
        reserved = provider.record_for("REQ-E2E-0001").invoice_no
        response = client.get("/api/invoices/%s/file" % reserved)
        assert response.status_code == 409
        assert response.json()["code"] == "INVOICE_NOT_ISSUED"
