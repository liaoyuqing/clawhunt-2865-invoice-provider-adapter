# -*- coding: utf-8 -*-
"""The InvoiceProvider protocol every vendor implementation must satisfy."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from .models import IssueRequest, IssueResult, QueryResult, RedFlushResult


@runtime_checkable
class InvoiceProvider(Protocol):
    """Uniform electronic-invoice interface.

    Implementations translate vendor specifics (HTTP auth, signature, polling
    schedule) into these four calls. All of them may raise InvoiceError with a
    stable code from invoice_adapter.errors.ErrorCode.
    """

    def issue(self, req: IssueRequest) -> IssueResult:
        """Submit an issue request and return the acceptance receipt.

        Idempotent on req.request_no: replaying the same request must not
        produce a second invoice.
        """

    def query(self, request_no: str) -> QueryResult:
        """Return the current state of request_no."""

    def red_flush(self, invoice_no: str, reason: str) -> RedFlushResult:
        """Apply for a red (negative) invoice against invoice_no."""

    def download(self, invoice_no: str, fmt: str = "pdf") -> bytes:
        """Return the invoice file bytes for fmt in {pdf, ofd}."""
