# -*- coding: utf-8 -*-
"""MockInvoiceProvider: a fully local, deterministic invoice vendor.

It exists for three jobs:
  1. let the platform integrate before a real vendor contract is signed;
  2. act as the external-dependency stub in end-to-end tests;
  3. prove failure handling by injecting vendor faults on demand.

Nothing here talks to the network and nothing is a lawful invoice.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Callable, Dict, List, Optional

from .errors import ErrorCode, InvoiceError
from .models import (
    BuyerInfo,
    InvoiceStatus,
    IssueRequest,
    IssueResult,
    QueryResult,
    RedFlushResult,
)
from .ofd import build_ofd
from .pdf import build_pdf, invoice_lines
from .validation import validate_tax_id

MOCK_INVOICE_PREFIX = "MOCK"


@dataclass
class MockFault:
    """Injectable vendor fault.

    kind:
        timeout      - the vendor hangs; only the adapter deadline can stop it
        raise_timeout- the vendor answers with a transport timeout error
        unavailable  - the vendor answers 503 style
        tax_id_invalid - the vendor rejects the buyer tax id
        rejected     - a generic business rejection
    times: how many calls the fault fires for before healing. -1 means forever.
    """

    kind: str
    times: int = -1
    hang_seconds: float = 5.0


@dataclass
class MockInvoiceRecord:
    request_no: str
    invoice_no: str
    status: InvoiceStatus
    buyer: BuyerInfo
    invoice_type: str
    issue_date: str
    amount_total_cents: int
    tax_total_cents: int
    lines: List[dict]
    fingerprint: str
    created_at: datetime
    polls_until_issued: int = 0
    query_count: int = 0
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    red_invoice_no: Optional[str] = None
    red_reason: Optional[str] = None


class MockInvoiceProvider:
    """In-memory implementation of the InvoiceProvider protocol."""

    def __init__(
        self,
        *,
        polls_until_issued: int = 0,
        invoice_seq_start: int = 1,
        clock: Optional[Callable[[], datetime]] = None,
        hang_seconds: float = 5.0,
    ) -> None:
        self._lock = threading.RLock()
        self._records: Dict[str, MockInvoiceRecord] = {}
        self._by_invoice_no: Dict[str, str] = {}
        self._red: Dict[str, RedFlushResult] = {}
        self._faults: Dict[str, List[MockFault]] = {}
        self._global_faults: List[MockFault] = []
        self.polls_until_issued = max(0, int(polls_until_issued))
        self._seq = int(invoice_seq_start)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.default_hang_seconds = hang_seconds
        self.issued_count = 0
        self.issue_attempts = 0

    # ------------------------------------------------------------- fault control

    def inject(self, kind: str, *, request_no: Optional[str] = None, times: int = -1, hang_seconds: Optional[float] = None) -> "MockInvoiceProvider":
        """Arm a fault, globally or for one request_no."""
        fault = MockFault(kind=kind, times=times, hang_seconds=hang_seconds or self.default_hang_seconds)
        with self._lock:
            if request_no is None:
                self._global_faults.append(fault)
            else:
                self._faults.setdefault(request_no, []).append(fault)
        return self

    def clear_faults(self) -> "MockInvoiceProvider":
        with self._lock:
            self._faults.clear()
            self._global_faults.clear()
        return self

    def _take_fault(self, request_no: str) -> Optional[MockFault]:
        with self._lock:
            for pool in (self._faults.get(request_no, []), self._global_faults):
                while pool:
                    fault = pool[0]
                    if fault.times == 0:
                        pool.pop(0)
                        continue
                    if fault.times > 0:
                        fault.times -= 1
                    return fault
            return None

    def _apply_fault(self, fault: MockFault) -> None:
        if fault.kind == "timeout":
            time.sleep(fault.hang_seconds)
            return
        if fault.kind == "raise_timeout":
            raise InvoiceError(
                ErrorCode.PROVIDER_TIMEOUT,
                "vendor transport timed out",
                details={"vendor": "mock"},
            )
        if fault.kind == "unavailable":
            raise InvoiceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "vendor is temporarily unavailable",
                details={"vendor": "mock", "http_status": 503},
            )
        if fault.kind == "tax_id_invalid":
            raise InvoiceError(
                ErrorCode.BUYER_TAX_ID_INVALID,
                "vendor rejected the buyer tax id",
                details={"field": "buyer.tax_id", "vendor": "mock"},
            )
        if fault.kind == "rejected":
            raise InvoiceError(
                ErrorCode.PROVIDER_REJECTED,
                "vendor rejected the request",
                details={"vendor": "mock"},
            )
        raise InvoiceError(
            ErrorCode.CONFIG_ERROR,
            "unknown injected fault %r" % fault.kind,
            retryable=False,
        )

    # ------------------------------------------------------------------- issue

    def issue(self, req: IssueRequest) -> IssueResult:
        with self._lock:
            self.issue_attempts += 1

        fault = self._take_fault(req.request_no)
        if fault is not None:
            self._apply_fault(fault)

        # The vendor validates independently of the adapter's pre-flight check.
        validate_tax_id(req.buyer.tax_id)

        fingerprint = req.fingerprint()
        with self._lock:
            existing = self._records.get(req.request_no)
            if existing is not None:
                if existing.fingerprint != fingerprint:
                    raise InvoiceError(
                        ErrorCode.IDEMPOTENCY_CONFLICT,
                        "request_no already issued with a different payload",
                        details={"request_no": req.request_no, "invoice_no": existing.invoice_no},
                    )
                return IssueResult(
                    request_no=existing.request_no,
                    status=existing.status,
                    accepted_at=existing.created_at,
                    invoice_no=existing.invoice_no if existing.status is InvoiceStatus.ISSUED else None,
                    issue_date=existing.issue_date if existing.status is InvoiceStatus.ISSUED else None,
                    pdf_url=self._file_url(existing.invoice_no, "pdf") if existing.status is InvoiceStatus.ISSUED else None,
                    ofd_url=self._file_url(existing.invoice_no, "ofd") if existing.status is InvoiceStatus.ISSUED else None,
                    idempotent_replay=True,
                )

            totals = req.totals_cents()
            invoice_no = self._next_invoice_no()
            record = MockInvoiceRecord(
                request_no=req.request_no,
                invoice_no=invoice_no,
                status=InvoiceStatus.PROCESSING,
                buyer=req.buyer,
                invoice_type=req.invoice_type.value,
                issue_date=self._clock().date().isoformat(),
                amount_total_cents=totals["amount_total_cents"],
                tax_total_cents=totals["tax_total_cents"],
                lines=[line.model_dump(mode="json") for line in req.resolved_lines()],
                fingerprint=fingerprint,
                created_at=self._clock(),
                polls_until_issued=self.polls_until_issued,
            )
            self._records[req.request_no] = record
            self._by_invoice_no[invoice_no] = req.request_no
            self.issued_count += 1
            if self.polls_until_issued == 0:
                self._mark_issued(record)
            return IssueResult(
                request_no=record.request_no,
                status=record.status,
                accepted_at=record.created_at,
                invoice_no=record.invoice_no if record.status is InvoiceStatus.ISSUED else None,
                issue_date=record.issue_date if record.status is InvoiceStatus.ISSUED else None,
                pdf_url=self._file_url(record.invoice_no, "pdf") if record.status is InvoiceStatus.ISSUED else None,
                ofd_url=self._file_url(record.invoice_no, "ofd") if record.status is InvoiceStatus.ISSUED else None,
                idempotent_replay=False,
            )

    def _mark_issued(self, record: MockInvoiceRecord) -> None:
        record.status = InvoiceStatus.ISSUED

    def _next_invoice_no(self) -> str:
        stamp = self._clock().strftime("%Y%m%d")
        value = "%s%s%06d" % (MOCK_INVOICE_PREFIX, stamp, self._seq)
        self._seq += 1
        return value

    @staticmethod
    def _file_url(invoice_no: str, fmt: str) -> str:
        return "mock://invoices/%s.%s" % (invoice_no, fmt)

    # ------------------------------------------------------------------- query

    def query(self, request_no: str) -> QueryResult:
        fault = self._take_fault(request_no)
        if fault is not None:
            self._apply_fault(fault)
        with self._lock:
            record = self._records.get(request_no)
            if record is None:
                raise InvoiceError(
                    ErrorCode.REQUEST_NOT_FOUND,
                    "unknown request_no",
                    details={"request_no": request_no},
                )
            record.query_count += 1
            if record.status is InvoiceStatus.PROCESSING:
                if record.query_count > record.polls_until_issued:
                    self._mark_issued(record)
            issued = record.status is InvoiceStatus.ISSUED
            return QueryResult(
                request_no=record.request_no,
                status=record.status,
                invoice_no=record.invoice_no if issued else None,
                issue_date=record.issue_date if issued else None,
                pdf_url=self._file_url(record.invoice_no, "pdf") if issued else None,
                ofd_url=self._file_url(record.invoice_no, "ofd") if issued else None,
                error_code=record.error_code,
                error_message=record.error_message,
                red_flushed=record.red_invoice_no is not None,
                red_invoice_no=record.red_invoice_no,
                query_count=record.query_count,
            )

    # --------------------------------------------------------------- red flush

    def red_flush(self, invoice_no: str, reason: str) -> RedFlushResult:
        if not (reason or "").strip():
            raise InvoiceError(ErrorCode.VALIDATION_ERROR, "reason is required for a red invoice")
        fault = self._take_fault(invoice_no)
        if fault is not None:
            self._apply_fault(fault)
        with self._lock:
            request_no = self._by_invoice_no.get(invoice_no)
            if request_no is None:
                raise InvoiceError(
                    ErrorCode.INVOICE_NOT_FOUND,
                    "unknown invoice_no",
                    details={"invoice_no": invoice_no},
                )
            record = self._records[request_no]
            if record.status is not InvoiceStatus.ISSUED:
                raise InvoiceError(
                    ErrorCode.NOT_ISSUED,
                    "only an issued invoice can be red flushed",
                    details={"invoice_no": invoice_no, "status": record.status.value},
                )
            if invoice_no in self._red:
                raise InvoiceError(
                    ErrorCode.ALREADY_RED_FLUSHED,
                    "invoice already has a red invoice",
                    details={"invoice_no": invoice_no, "red_invoice_no": self._red[invoice_no].red_invoice_no},
                )
            red_no = self._next_invoice_no()
            record.red_invoice_no = red_no
            record.red_reason = reason.strip()
            result = RedFlushResult(
                request_no=record.request_no,
                invoice_no=invoice_no,
                red_invoice_no=red_no,
                status=InvoiceStatus.ISSUED,
                reason=record.red_reason,
                applied_at=self._clock(),
                pdf_url=self._file_url(red_no, "pdf"),
                ofd_url=self._file_url(red_no, "ofd"),
            )
            self._red[invoice_no] = result
            self._by_invoice_no[red_no] = record.request_no
            return result

    # ----------------------------------------------------------------- download

    def download(self, invoice_no: str, fmt: str = "pdf") -> bytes:
        normalised = (fmt or "").strip().lower()
        if normalised not in ("pdf", "ofd"):
            raise InvoiceError(
                ErrorCode.FORMAT_UNSUPPORTED,
                "only pdf and ofd are supported",
                details={"format": fmt},
            )
        with self._lock:
            request_no = self._by_invoice_no.get(invoice_no)
            record = self._records.get(request_no) if request_no else None
            if record is None or (record.invoice_no != invoice_no and record.red_invoice_no != invoice_no):
                raise InvoiceError(
                    ErrorCode.INVOICE_NOT_FOUND,
                    "unknown invoice_no",
                    details={"invoice_no": invoice_no},
                )
            if record.status is not InvoiceStatus.ISSUED:
                raise InvoiceError(
                    ErrorCode.NOT_ISSUED,
                    "invoice is not issued yet",
                    details={"invoice_no": invoice_no, "status": record.status.value},
                )
            is_red = record.red_invoice_no == invoice_no
            if normalised == "ofd":
                data = self._render_ofd(record, is_red)
            else:
                data = self._render(record, is_red)
        return data

    def _render(self, record: MockInvoiceRecord, is_red: bool) -> bytes:
        rows = []
        for line in record.lines:
            rows.append(
                (
                    line["item_name"] + (" (RED)" if is_red else ""),
                    "%g" % float(line["quantity"]),
                    int(line["amount_cents"]),
                    "%g" % float(line["tax_rate"]),
                    int(line["tax_cents"]),
                )
            )
        type_label = "digital special" if record.invoice_type.endswith("special") else "digital general"
        lines = invoice_lines(
            invoice_no=record.red_invoice_no if is_red else record.invoice_no,
            issue_date=record.issue_date,
            buyer_name=record.buyer.name,
            buyer_tax_id=record.buyer.tax_id,
            rows=rows,
            amount_total_cents=record.amount_total_cents,
            tax_total_cents=record.tax_total_cents,
            invoice_type_label=type_label,
            request_no=record.request_no,
        )
        if lines and is_red:
            lines.append((10, "RED INVOICE for %s" % record.invoice_no))
        return build_pdf(lines, title="Mock invoice %s" % record.invoice_no)

    def _render_ofd(self, record: MockInvoiceRecord, is_red: bool) -> bytes:
        rows = [
            (
                line["item_name"] + (" (RED)" if is_red else ""),
                int(line["amount_cents"]),
                "%g" % float(line["tax_rate"]),
                int(line["tax_cents"]),
            )
            for line in record.lines
        ]
        return build_ofd(
            invoice_no=record.red_invoice_no if is_red else record.invoice_no,
            issue_date=record.issue_date,
            buyer_name=record.buyer.name,
            buyer_tax_id=record.buyer.tax_id,
            rows=rows,
            amount_total_cents=record.amount_total_cents,
            tax_total_cents=record.tax_total_cents,
        )

    # ---------------------------------------------------------------- utilities

    def record_for(self, request_no: str) -> Optional[MockInvoiceRecord]:
        with self._lock:
            return self._records.get(request_no)

    def reset(self) -> None:
        with self._lock:
            self._records.clear()
            self._by_invoice_no.clear()
            self._red.clear()
            self._faults.clear()
            self._global_faults.clear()
            self.issued_count = 0
            self.issue_attempts = 0
            self._seq = 1

    def invoice_count(self) -> int:
        """How many distinct invoices exist (red invoices are separate)."""
        with self._lock:
            return len(self._records) + len(self._red)
