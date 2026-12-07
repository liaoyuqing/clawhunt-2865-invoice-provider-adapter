# -*- coding: utf-8 -*-
"""Semantic validation shared by all provider implementations.

Pydantic handles shape (types, ranges, patterns). This module handles the
business rules that must hold before a vendor is ever called, so bad payloads
never burn a provider quota.
"""
from __future__ import annotations

from typing import Iterable

from .errors import ErrorCode, InvoiceError
from .models import InvoiceLine, InvoiceType, IssueRequest

USCC_CHARSET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
SPECIAL_REQUIRED_FIELDS = ("address", "phone", "bank_name", "bank_account")


def uscc_check_char(body17: str) -> str:
    """Compute the 18th character of a unified social credit code."""
    total = 0
    for char, weight in zip(body17, USCC_WEIGHTS):
        total += USCC_CHARSET.index(char) * weight
    return USCC_CHARSET[(31 - total % 31) % 31]


def validate_tax_id(tax_id: str) -> str:
    """Validate an 18-character unified social credit code, checksum included."""
    value = (tax_id or "").strip().upper()
    if len(value) != 18:
        raise InvoiceError(
            ErrorCode.BUYER_TAX_ID_INVALID,
            "tax_id must be exactly 18 characters",
            details={"field": "buyer.tax_id", "length": len(value)},
        )
    bad = [c for c in value if c not in USCC_CHARSET]
    if bad:
        raise InvoiceError(
            ErrorCode.BUYER_TAX_ID_INVALID,
            "tax_id contains characters outside the unified social credit code alphabet",
            details={"field": "buyer.tax_id", "invalid_chars": bad},
        )
    expected = uscc_check_char(value[:17])
    if value[17] != expected:
        raise InvoiceError(
            ErrorCode.BUYER_TAX_ID_INVALID,
            "tax_id checksum mismatch",
            details={"field": "buyer.tax_id", "expected_check_char": expected},
        )
    return value


def validate_lines(lines: Iterable[InvoiceLine]) -> None:
    """Reject lines whose supplied amount/tax disagree with the computed value."""
    for index, line in enumerate(lines, start=1):
        expected_amount = line.resolved_amount_cents()
        if line.amount_cents is not None and line.amount_cents != expected_amount:
            raise InvoiceError(
                ErrorCode.LINE_INVALID,
                "line amount does not match quantity x unit price",
                details={
                    "line": index,
                    "field": "amount_cents",
                    "expected": expected_amount,
                    "actual": line.amount_cents,
                },
            )
        expected_tax = line.resolved_tax_cents()
        if line.tax_cents is not None and line.tax_cents != expected_tax:
            raise InvoiceError(
                ErrorCode.LINE_TAX_MISMATCH,
                "line tax does not match amount x rate rounded half-up",
                details={
                    "line": index,
                    "field": "tax_cents",
                    "expected": expected_tax,
                    "actual": line.tax_cents,
                },
            )


def validate_buyer_block(req: IssueRequest) -> None:
    """A special VAT invoice must carry the full buyer address/phone/bank block."""
    if req.invoice_type is not InvoiceType.DIGITAL_SPECIAL:
        return
    missing = [name for name in SPECIAL_REQUIRED_FIELDS if not getattr(req.buyer, name)]
    if missing:
        raise InvoiceError(
            ErrorCode.BUYER_INFO_REQUIRED,
            "digital special invoice requires buyer address, phone, bank name and account",
            details={"missing": missing},
        )


def validate_receive(req: IssueRequest) -> None:
    """Email and SMS delivery need a destination."""
    if req.receive.value in ("email", "sms") and not req.receiver:
        raise InvoiceError(
            ErrorCode.VALIDATION_ERROR,
            "receiver is required when receive is email or sms",
            details={"receive": req.receive.value},
        )


def validate_issue_request(req: IssueRequest) -> IssueRequest:
    """Full pre-flight check. Returns the request for convenient chaining."""
    validate_tax_id(req.buyer.tax_id)
    validate_buyer_block(req)
    validate_lines(req.lines)
    validate_receive(req)
    return req
