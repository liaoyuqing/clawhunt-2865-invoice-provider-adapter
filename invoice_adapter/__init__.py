# -*- coding: utf-8 -*-
"""invoice_adapter - uniform electronic invoice interface with a mock vendor.

Public surface:

    InvoiceProvider           the 4-method Protocol
    IssueRequest / QueryResult / RedFlushResult / IssueResult
    MockInvoiceProvider       local vendor used by tests and by e2e stubs
    RetryingInvoiceAdapter    timeout + bounded retry + idempotency decorator
    build_adapter()           reads INVOICE_PROVIDER from the environment
"""
from __future__ import annotations

from .errors import RETRYABLE_CODES, ErrorCode, InvoiceError
from .factory import build_adapter, build_provider, provider_name, register_provider
from .http_provider import HttpInvoiceProvider
from .mock import MockInvoiceProvider
from .models import (
    BuyerInfo,
    FaultKind,
    InvoiceLine,
    InvoiceStatus,
    InvoiceType,
    IssueRequest,
    IssueResult,
    ProviderInfo,
    QueryResult,
    ReceiveMethod,
    RedFlushResult,
)
from .protocol import InvoiceProvider
from .retry import CallRecord, RetryPolicy, RetryingInvoiceAdapter
from .tax import compute_line_amount, compute_line_tax, round_cents, sum_tax
from .validation import uscc_check_char, validate_issue_request, validate_tax_id

__version__ = "1.0.0"

__all__ = [
    "BuyerInfo",
    "CallRecord",
    "ErrorCode",
    "FaultKind",
    "HttpInvoiceProvider",
    "InvoiceError",
    "InvoiceLine",
    "InvoiceProvider",
    "InvoiceStatus",
    "InvoiceType",
    "IssueRequest",
    "IssueResult",
    "MockInvoiceProvider",
    "ProviderInfo",
    "QueryResult",
    "RETRYABLE_CODES",
    "ReceiveMethod",
    "RedFlushResult",
    "RetryPolicy",
    "RetryingInvoiceAdapter",
    "build_adapter",
    "build_provider",
    "compute_line_amount",
    "compute_line_tax",
    "provider_name",
    "register_provider",
    "round_cents",
    "sum_tax",
    "uscc_check_char",
    "validate_issue_request",
    "validate_tax_id",
]
