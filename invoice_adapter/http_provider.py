# -*- coding: utf-8 -*-
"""HTTP provider stub for a real vendor speaking the same JSON contract.

It is deliberately thin: signature quirks, vendor specific payload shapes and
polling policies belong in a subclass. The contract used here is documented in
docs/VENDOR-INTEGRATION.md and exercised by tests/test_http_provider.py against
a local stub server built with httpx.MockTransport.

Only httpx is used. No third party invoicing SDK is imported anywhere.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

import httpx

from .errors import ErrorCode, InvoiceError
from .models import IssueRequest, IssueResult, InvoiceStatus, QueryResult, RedFlushResult

RETRYABLE_HTTP = frozenset({408, 425, 429, 500, 502, 503, 504})
_ERROR_BY_STATUS = {
    400: ErrorCode.VALIDATION_ERROR,
    401: ErrorCode.CONFIG_ERROR,
    403: ErrorCode.CONFIG_ERROR,
    404: ErrorCode.REQUEST_NOT_FOUND,
    409: ErrorCode.IDEMPOTENCY_CONFLICT,
    422: ErrorCode.VALIDATION_ERROR,
}


class HttpInvoiceProvider:
    """Transport adapter: JSON in, JSON out, errors mapped to ErrorCode."""

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float = 10.0,
        *,
        transport: Optional[httpx.BaseTransport] = None,
        client: Optional[httpx.Client] = None,
        path_prefix: str = "/v1",
    ) -> None:
        if not base_url:
            raise InvoiceError(ErrorCode.CONFIG_ERROR, "base_url is required", retryable=False)
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = float(timeout)
        self.path_prefix = path_prefix.rstrip("/")
        self._owned = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=transport,
            headers={"accept": "application/json"},
        )

    def close(self) -> None:
        if self._owned:
            self._client.close()

    def __enter__(self) -> "HttpInvoiceProvider":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ transport

    def _headers(self) -> Dict[str, str]:
        return {"authorization": "Token " + self._token, "content-type": "application/json"}

    def _request(self, method: str, path: str, *, json_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = self.path_prefix + path
        try:
            response = self._client.request(method, url, json=json_body, headers=self._headers())
        except httpx.TimeoutException:
            raise InvoiceError(
                ErrorCode.PROVIDER_TIMEOUT,
                "vendor did not answer within %.1fs" % self.timeout,
                details={"path": path, "timeout": self.timeout},
            ) from None
        except httpx.HTTPError as exc:
            raise InvoiceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "vendor transport failed: %s" % type(exc).__name__,
                details={"path": path},
            ) from None
        if response.status_code >= 400:
            self._raise_for_response(response, path)
        try:
            payload = response.json()
        except ValueError:
            raise InvoiceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "vendor returned a non JSON body",
                details={"path": path, "http_status": response.status_code},
            ) from None
        if not isinstance(payload, dict):
            raise InvoiceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "vendor returned an unexpected payload shape",
                details={"path": path},
            )
        return payload

    def _raise_for_response(self, response: httpx.Response, path: str) -> None:
        status = response.status_code
        body: Dict[str, Any] = {}
        try:
            candidate = response.json()
            if isinstance(candidate, dict):
                body = candidate
        except ValueError:
            body = {}
        code = _ERROR_BY_STATUS.get(status)
        if code is None:
            code = ErrorCode.PROVIDER_UNAVAILABLE if status in RETRYABLE_HTTP else ErrorCode.PROVIDER_REJECTED
        message = str(body.get("message") or body.get("error") or "vendor returned HTTP %d" % status)
        raise InvoiceError(
            code,
            message,
            details={"path": path, "http_status": status, "vendor_code": body.get("code")},
        )

    # ---------------------------------------------------------------------- calls

    def issue(self, req: IssueRequest) -> IssueResult:
        payload = req.model_dump(mode="json")
        body = self._request("POST", "/invoices", json_body=payload)
        return IssueResult(
            request_no=str(body.get("request_no") or req.request_no),
            status=InvoiceStatus(body.get("status", "processing")),
            accepted_at=_parse_dt(body.get("accepted_at")),
            invoice_no=body.get("invoice_no"),
            issue_date=body.get("issue_date"),
            pdf_url=body.get("pdf_url"),
            ofd_url=body.get("ofd_url"),
            idempotent_replay=bool(body.get("idempotent_replay", False)),
        )

    def query(self, request_no: str) -> QueryResult:
        body = self._request("GET", "/invoices/%s" % request_no)
        return QueryResult(
            request_no=str(body.get("request_no") or request_no),
            status=InvoiceStatus(body.get("status", "processing")),
            invoice_no=body.get("invoice_no"),
            issue_date=body.get("issue_date"),
            pdf_url=body.get("pdf_url"),
            ofd_url=body.get("ofd_url"),
            error_code=body.get("error_code"),
            error_message=body.get("error_message"),
            red_flushed=bool(body.get("red_flushed", False)),
            red_invoice_no=body.get("red_invoice_no"),
            query_count=int(body.get("query_count", 1)),
        )

    def red_flush(self, invoice_no: str, reason: str) -> RedFlushResult:
        body = self._request(
            "POST",
            "/invoices/%s/red-flush" % invoice_no,
            json_body={"reason": reason},
        )
        return RedFlushResult(
            request_no=str(body.get("request_no", "")),
            invoice_no=str(body.get("invoice_no") or invoice_no),
            red_invoice_no=str(body.get("red_invoice_no", "")),
            status=InvoiceStatus(body.get("status", "issued")),
            reason=str(body.get("reason") or reason),
            applied_at=_parse_dt(body.get("applied_at")),
            pdf_url=body.get("pdf_url"),
            ofd_url=body.get("ofd_url"),
        )

    def download(self, invoice_no: str, fmt: str = "pdf") -> bytes:
        normalised = (fmt or "").strip().lower()
        if normalised not in ("pdf", "ofd"):
            raise InvoiceError(
                ErrorCode.FORMAT_UNSUPPORTED,
                "only pdf and ofd are supported",
                details={"format": fmt},
            )
        path = self.path_prefix + "/invoices/%s/file" % invoice_no
        try:
            response = self._client.get(
                path,
                params={"format": normalised},
                headers=self._headers(),
            )
        except httpx.TimeoutException:
            raise InvoiceError(
                ErrorCode.PROVIDER_TIMEOUT,
                "vendor did not answer within %.1fs" % self.timeout,
                details={"path": path},
            ) from None
        except httpx.HTTPError:
            raise InvoiceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "vendor transport failed during download",
                details={"path": path},
            ) from None
        if response.status_code >= 400:
            self._raise_for_response(response, path)
        return response.content


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.now(timezone.utc)
