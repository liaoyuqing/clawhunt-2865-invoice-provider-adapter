# -*- coding: utf-8 -*-
"""Machine readable acceptance evidence.

Runs the four acceptance criteria as executable checks and writes a fixed-field
log to docs/checks/ac-states.log. Fields: AC | check | expected | actual | file.

Usage:
    python scripts/ac_evidence.py [--out docs/checks/ac-states.log]

Exit code 0 only when every check passes; 1 otherwise. It never touches the
network.
"""
from __future__ import annotations

import argparse
import io
import os
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invoice_adapter import (  # noqa: E402
    ErrorCode,
    InvoiceError,
    InvoiceStatus,
    MockInvoiceProvider,
    RetryPolicy,
    RetryingInvoiceAdapter,
)
from invoice_adapter.samples import ROUNDING_CASES, ROUNDING_EXPECTED, sample_request  # noqa: E402

ROWS: List[Tuple[str, str, str, str, str]] = []


def record(ac: str, check: str, expected: object, actual: object, evidence: str) -> bool:
    ok = expected == actual
    ROWS.append((ac, check, str(expected), str(actual), evidence))
    return ok


def check_ac1() -> bool:
    """Four methods implemented, success and failure branch both covered."""
    mock = MockInvoiceProvider()
    ok = True
    req = sample_request("REQ-EV-0101")
    issued = mock.issue(req)
    ok &= record("AC1", "issue.success", "issued", issued.status.value, "tests/test_mock_provider.py::TestIssueSuccess")

    bad_req = req.model_copy(update={"request_no": "REQ-EV-0102"})
    try:
        mock.issue(bad_req.model_copy(update={"buyer": req.buyer.model_copy(update={"tax_id": "91350211M000ABCDX"})}))
        issue_failure = "no-error"
    except InvoiceError as error:
        issue_failure = error.code_value
    ok &= record("AC1", "issue.failure", "INVOICE_BUYER_TAX_ID_INVALID", issue_failure, "tests/test_mock_provider.py::TestIssueFailure")

    ok &= record("AC1", "query.success", "issued", mock.query("REQ-EV-0101").status.value, "tests/test_mock_provider.py::TestQuery")
    try:
        mock.query("REQ-EV-9999")
        query_failure = "no-error"
    except InvoiceError as error:
        query_failure = error.code_value
    ok &= record("AC1", "query.failure", "INVOICE_REQUEST_NOT_FOUND", query_failure, "tests/test_mock_provider.py::TestQuery")

    red = mock.red_flush(issued.invoice_no, "evidence run")
    ok &= record("AC1", "red_flush.success", "issued", red.status.value, "tests/test_mock_provider.py::TestRedFlush")
    try:
        mock.red_flush(issued.invoice_no, "duplicate")
        red_failure = "no-error"
    except InvoiceError as error:
        red_failure = error.code_value
    ok &= record("AC1", "red_flush.failure", "INVOICE_ALREADY_RED_FLUSHED", red_failure, "tests/test_mock_provider.py::TestRedFlush")

    data = mock.download(issued.invoice_no, "pdf")
    ok &= record("AC1", "download.success", "%PDF-1.7", data[:8].decode("latin-1"), "tests/test_mock_provider.py::TestDownload")
    try:
        mock.download(issued.invoice_no, "xml")
        download_failure = "no-error"
    except InvoiceError as error:
        download_failure = error.code_value
    ok &= record("AC1", "download.failure", "INVOICE_FORMAT_UNSUPPORTED", download_failure, "tests/test_mock_provider.py::TestDownload")
    return bool(ok)


def check_ac2() -> bool:
    """Same request_no issued once; replays return the same invoice."""
    mock = MockInvoiceProvider()
    adapter = RetryingInvoiceAdapter(mock, policy=RetryPolicy(max_retries=3, call_timeout=1), sleeper=lambda _: None)
    req = sample_request("REQ-EV-0201")
    first = adapter.issue(req)
    second = adapter.issue(req)
    third = adapter.issue(req)
    ok = True
    ok &= record("AC2", "invoice_count_after_3_issues", 1, mock.invoice_count(), "tests/test_adapter_retry.py::TestIdempotency")
    ok &= record("AC2", "provider_calls", 1, mock.issue_attempts, "tests/test_adapter_retry.py::TestIdempotency")
    ok &= record("AC2", "same_invoice_no", True, first.invoice_no == second.invoice_no == third.invoice_no, "tests/test_adapter_retry.py::TestIdempotency")
    ok &= record("AC2", "replay_flag", True, second.idempotent_replay, "tests/test_adapter_retry.py::TestIdempotency")

    changed = req.model_copy(update={"lines": [req.lines[0].model_copy(update={"unit_price_cents": 7})] + req.lines[1:]})
    try:
        adapter.issue(changed)
        conflict = "no-error"
    except InvoiceError as error:
        conflict = error.code_value
    ok &= record("AC2", "changed_payload_conflict", "INVOICE_IDEMPOTENCY_CONFLICT", conflict, "tests/test_adapter_retry.py::TestIdempotency")
    ok &= record("AC2", "invoice_count_after_conflict", 1, mock.invoice_count(), "tests/test_adapter_retry.py::TestIdempotency")
    return bool(ok)


def check_ac3() -> bool:
    """Injected timeout retries exactly 3 times then fails with a stable code."""
    mock = MockInvoiceProvider()
    delays: List[float] = []
    adapter = RetryingInvoiceAdapter(
        mock,
        policy=RetryPolicy(max_retries=3, backoff_base=0.05, backoff_max=0.5, call_timeout=0.2),
        sleeper=delays.append,
    )
    mock.inject("timeout", request_no="REQ-EV-0301", times=-1, hang_seconds=3.0)
    ok = True
    code = message = "no-error"
    attempts = 0
    start = datetime.now(timezone.utc)
    try:
        adapter.issue(sample_request("REQ-EV-0301"))
    except InvoiceError as error:
        code = error.code_value
        message = error.message
        attempts = error.attempts or 0
    elapsed = (datetime.now(timezone.utc) - start).total_seconds()
    ok &= record("AC3", "error_code", "INVOICE_PROVIDER_TIMEOUT", code, "tests/test_adapter_retry.py::TestBoundedRetry")
    ok &= record("AC3", "vendor_calls", 4, mock.issue_attempts, "tests/test_adapter_retry.py::TestBoundedRetry")
    ok &= record("AC3", "reported_attempts", 4, attempts, "tests/test_adapter_retry.py::TestBoundedRetry")
    ok &= record("AC3", "backoff_waits", 3, len(delays), "tests/test_adapter_retry.py::TestBoundedRetry")
    ok &= record(
        "AC3",
        "backoff_series",
        "[0.05, 0.1, 0.2]",
        str([round(value, 4) for value in delays]),
        "tests/test_adapter_retry.py::TestBoundedRetry",
    )
    ok &= record("AC3", "bounded_elapsed_lt_3s", True, elapsed < 3.0, "tests/test_adapter_retry.py::TestBoundedRetry")
    ok &= record("AC3", "message_non_empty", True, bool(message), "tests/test_adapter_retry.py::TestBoundedRetry")
    return bool(ok)


def check_ac4() -> bool:
    """Ten lines: tax equals the hand computed expected value, cent by cent."""
    mock = MockInvoiceProvider()
    req = sample_request("REQ-EV-0401")
    mock.issue(req)
    record_lines = mock.record_for(req.request_no).lines
    ok = True
    for index, (case, expected) in enumerate(zip(ROUNDING_CASES, ROUNDING_EXPECTED), start=1):
        ok &= record(
            "AC4",
            "line%02d.%s" % (index, case[0]),
            expected,
            int(record_lines[index - 1]["tax_cents"]),
            "tests/test_rounding_ac4.py",
        )
    ok &= record("AC4", "tax_total", sum(ROUNDING_EXPECTED), req.totals_cents()["tax_total_cents"], "tests/test_rounding_ac4.py")
    return bool(ok)


def check_extras() -> bool:
    """Non-AC guarantees worth recording: document formats and provider selection."""
    mock = MockInvoiceProvider()
    req = sample_request("REQ-EV-0501")
    issued = mock.issue(req)
    pdf = mock.download(issued.invoice_no, "pdf")
    ofd = mock.download(issued.invoice_no, "ofd")
    ok = True
    ok &= record("EXTRA", "pdf_magic", "%PDF-1.7", pdf[:8].decode("latin-1"), "invoice_adapter/pdf.py")
    ok &= record("EXTRA", "pdf_eof", True, pdf.rstrip().endswith(b"%%EOF"), "invoice_adapter/pdf.py")
    with zipfile.ZipFile(io.BytesIO(ofd)) as package:
        names = sorted(package.namelist())
    ok &= record(
        "EXTRA",
        "ofd_entries",
        "['Doc_0/Document.xml', 'Doc_0/Pages/Page_0/Content.xml', 'Doc_0/Res/Font_0.xml', 'Doc_0/Tags/CustomTags.xml', 'OFD.xml']",
        str(names),
        "invoice_adapter/ofd.py",
    )

    os.environ.pop("INVOICE_PROVIDER", None)
    from invoice_adapter import build_adapter

    adapter = build_adapter(env={"INVOICE_PROVIDER": "mock"}, sleeper=lambda _: None)
    ok &= record("EXTRA", "env_selects_mock", "MockInvoiceProvider", type(adapter.provider).__name__, "tests/test_factory.py")
    return bool(ok)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "docs" / "checks" / "ac-states.log"))
    args = parser.parse_args()

    results = [
        ("AC1", check_ac1()),
        ("AC2", check_ac2()),
        ("AC3", check_ac3()),
        ("AC4", check_ac4()),
        ("EXTRA", check_extras()),
    ]

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# generated by scripts/ac_evidence.py at " + datetime.now(timezone.utc).isoformat(timespec="seconds")]
    lines.append("AC | check | expected | actual | evidence")
    for row in ROWS:
        lines.append(" | ".join(row))
    lines.append("")
    for name, passed in results:
        lines.append("SUMMARY | %s | %s" % (name, "PASS" if passed else "FAIL"))
    text = "\n".join(lines) + "\n"
    out_path.write_text(text, encoding="utf-8")
    print(text)
    return 0 if all(passed for _, passed in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
