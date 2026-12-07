# -*- coding: utf-8 -*-
"""Error codes shared by every invoice provider implementation."""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Optional


class ErrorCode(str, Enum):
    """Stable, machine-readable error codes.

    The string value is the wire contract: callers switch on it, never on the
    human readable message.
    """

    VALIDATION_ERROR = "INVOICE_VALIDATION_ERROR"
    BUYER_TAX_ID_INVALID = "INVOICE_BUYER_TAX_ID_INVALID"
    BUYER_INFO_REQUIRED = "INVOICE_BUYER_INFO_REQUIRED"
    LINE_INVALID = "INVOICE_LINE_INVALID"
    LINE_TAX_MISMATCH = "INVOICE_LINE_TAX_MISMATCH"
    IDEMPOTENCY_CONFLICT = "INVOICE_IDEMPOTENCY_CONFLICT"
    REQUEST_NOT_FOUND = "INVOICE_REQUEST_NOT_FOUND"
    INVOICE_NOT_FOUND = "INVOICE_NOT_FOUND"
    NOT_ISSUED = "INVOICE_NOT_ISSUED"
    FORMAT_UNSUPPORTED = "INVOICE_FORMAT_UNSUPPORTED"
    ALREADY_RED_FLUSHED = "INVOICE_ALREADY_RED_FLUSHED"
    CONFIG_ERROR = "INVOICE_CONFIG_ERROR"
    PROVIDER_TIMEOUT = "INVOICE_PROVIDER_TIMEOUT"
    PROVIDER_UNAVAILABLE = "INVOICE_PROVIDER_UNAVAILABLE"
    PROVIDER_REJECTED = "INVOICE_PROVIDER_REJECTED"


RETRYABLE_CODES = frozenset({ErrorCode.PROVIDER_TIMEOUT, ErrorCode.PROVIDER_UNAVAILABLE})


class InvoiceError(Exception):
    """Single exception type crossing the adapter boundary.

    Attributes:
        code: an :class:`ErrorCode` member (carried as its string value).
        retryable: whether the adapter layer may retry the call.
        details: free-form context (field name, line index, attempt count...).
        attempts: how many provider calls were made before giving up, when known.
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: Optional[bool] = None,
        details: Optional[Dict[str, Any]] = None,
        attempts: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = (code in RETRYABLE_CODES) if retryable is None else retryable
        self.details = dict(details or {})
        self.attempts = attempts

    @property
    def code_value(self) -> str:
        return self.code.value

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"code": self.code.value, "message": self.message}
        if self.details:
            out["details"] = dict(self.details)
        if self.attempts is not None:
            out["attempts"] = self.attempts
        return out

    def __str__(self) -> str:  # pragma: no cover - trivial
        suffix = ""
        if self.details:
            suffix = " " + repr(self.details)
        return f"[{self.code.value}] {self.message}{suffix}"
