# -*- coding: utf-8 -*-
"""Request and response models for the invoice provider protocol.

All money values are integers in cents (fen). No float is ever stored.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .tax import compute_line_amount, compute_line_tax

TAX_ID_PATTERN = r"^[0-9A-HJ-NPQRTUWXY]{18}$"
TAX_CODE_PATTERN = r"^\d{10,20}$"
REQUEST_NO_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$"


class InvoiceType(str, Enum):
    """Two digital-invoice flavours supported by this adapter."""

    DIGITAL_GENERAL = "digital_general"
    DIGITAL_SPECIAL = "digital_special"


class ReceiveMethod(str, Enum):
    EMAIL = "email"
    SMS = "sms"
    DOWNLOAD = "download"


class InvoiceStatus(str, Enum):
    PROCESSING = "processing"
    ISSUED = "issued"
    FAILED = "failed"


class FaultKind(str, Enum):
    """Faults a mock (or a test double) may inject."""

    NONE = "none"
    TAX_ID_INVALID = "tax_id_invalid"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    REJECTED = "rejected"


class BuyerInfo(BaseModel):
    """Buyer block of a digital invoice request."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=120, description="buyer name")
    tax_id: str = Field(description="unified social credit code, 18 chars")
    address: Optional[str] = Field(default=None, max_length=200)
    phone: Optional[str] = Field(default=None, max_length=40)
    bank_name: Optional[str] = Field(default=None, max_length=120)
    bank_account: Optional[str] = Field(default=None, max_length=64)

    @field_validator("tax_id")
    @classmethod
    def _upper_tax_id(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("bank_account")
    @classmethod
    def _digits_only(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.replace(" ", "")
        if not cleaned.isdigit():
            raise ValueError("bank_account must contain digits only")
        return cleaned


class InvoiceLine(BaseModel):
    """One detail line. Amount and tax are optional inputs and are recomputed."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    item_name: str = Field(min_length=1, max_length=200)
    tax_code: str = Field(pattern=TAX_CODE_PATTERN)
    quantity: Decimal = Field(gt=0, decimal_places=6)
    unit_price_cents: int = Field(ge=0)
    amount_cents: Optional[int] = Field(default=None, ge=0)
    tax_rate: Decimal = Field(ge=0, le=1, decimal_places=4)
    tax_cents: Optional[int] = Field(default=None, ge=0)

    def resolved_amount_cents(self) -> int:
        return compute_line_amount(self.quantity, self.unit_price_cents)

    def resolved_tax_cents(self) -> int:
        amount = self.amount_cents if self.amount_cents is not None else self.resolved_amount_cents()
        return compute_line_tax(amount, self.tax_rate)

    def resolved(self) -> "InvoiceLine":
        """Return a copy with amount_cents and tax_cents filled in."""
        return self.model_copy(
            update={
                "amount_cents": self.resolved_amount_cents(),
                "tax_cents": self.resolved_tax_cents(),
            }
        )


class IssueRequest(BaseModel):
    """An idempotent issue request.

    request_no is the idempotency key: replaying the same request_no with the
    same payload must return the same acceptance instead of issuing again.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    request_no: str = Field(pattern=REQUEST_NO_PATTERN)
    invoice_type: InvoiceType = Field(default=InvoiceType.DIGITAL_GENERAL)
    buyer: BuyerInfo
    lines: List[InvoiceLine] = Field(min_length=1, max_length=200)
    remark: Optional[str] = Field(default=None, max_length=500)
    receive: ReceiveMethod = ReceiveMethod.DOWNLOAD
    receiver: Optional[str] = Field(default=None, max_length=120)
    org_id: Optional[str] = Field(default=None, max_length=64)
    site_id: Optional[str] = Field(default=None, max_length=64)

    def resolved_lines(self) -> List[InvoiceLine]:
        return [line.resolved() for line in self.lines]

    def totals_cents(self) -> dict:
        amount = 0
        tax = 0
        for line in self.resolved_lines():
            amount += int(line.amount_cents or 0)
            tax += int(line.tax_cents or 0)
        return {"amount_total_cents": amount, "tax_total_cents": tax}

    def fingerprint(self) -> str:
        """Stable digest of the business payload, used to detect replay drift."""
        payload = self.model_dump(mode="json", exclude={"receiver"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IssueResult(BaseModel):
    """Acceptance receipt returned by issue()."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_no: str
    status: InvoiceStatus = InvoiceStatus.PROCESSING
    accepted_at: datetime
    invoice_no: Optional[str] = None
    issue_date: Optional[str] = None
    pdf_url: Optional[str] = None
    ofd_url: Optional[str] = None
    idempotent_replay: bool = False


class QueryResult(BaseModel):
    """Result of query(request_no)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_no: str
    status: InvoiceStatus
    invoice_no: Optional[str] = None
    issue_date: Optional[str] = None
    pdf_url: Optional[str] = None
    ofd_url: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    red_flushed: bool = False
    red_invoice_no: Optional[str] = None
    query_count: int = 1


class RedFlushResult(BaseModel):
    """Result of red_flush(invoice_no, reason)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_no: str
    invoice_no: str
    red_invoice_no: str
    status: InvoiceStatus = InvoiceStatus.ISSUED
    reason: str
    applied_at: datetime
    pdf_url: Optional[str] = None
    ofd_url: Optional[str] = None


class ProviderInfo(BaseModel):
    """Small capability descriptor, handy in health checks and logs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    supports_ofd: bool = True
    supports_red_flush: bool = True
