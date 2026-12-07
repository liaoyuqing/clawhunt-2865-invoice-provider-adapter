# -*- coding: utf-8 -*-
"""Offline demo: issue, poll, download, red-flush, and a timeout drill.

Usage:
    python scripts/demo.py
    python scripts/demo.py --out data/out
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invoice_adapter import (
    ErrorCode,
    InvoiceError,
    MockInvoiceProvider,
    RetryPolicy,
    RetryingInvoiceAdapter,
)
from invoice_adapter.samples import ROUNDING_EXPECTED, sample_request


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=None, help="write pdf/ofd files into this directory")
    args = parser.parse_args()

    mock = MockInvoiceProvider()
    adapter = RetryingInvoiceAdapter(
        mock,
        policy=RetryPolicy(max_retries=3, backoff_base=0.01, call_timeout=0.5),
        sleeper=lambda _seconds: None,
    )
    req = sample_request("REQ-DEMO-0001")
    print("request_no:", req.request_no)
    print("lines:", len(req.lines), "| tax total:", req.totals_cents()["tax_total_cents"])

    issued = adapter.issue(req)
    print("issue ->", issued.status.value, issued.invoice_no, issued.issue_date)
    status = adapter.query(req.request_no)
    print("query ->", status.status.value, status.invoice_no)
    replay = adapter.issue(req)
    print("replay ->", replay.invoice_no, "replay flag:", replay.idempotent_replay)
    print("invoice count after replay:", mock.invoice_count())

    pdf = adapter.download(issued.invoice_no, "pdf")
    ofd = adapter.download(issued.invoice_no, "ofd")
    print("pdf bytes:", len(pdf), "sha256:", hashlib.sha256(pdf).hexdigest()[:16])
    print("ofd bytes:", len(ofd), "sha256:", hashlib.sha256(ofd).hexdigest()[:16])
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / (issued.invoice_no + ".pdf")).write_bytes(pdf)
        (out / (issued.invoice_no + ".ofd")).write_bytes(ofd)
        print("written to:", out)

    red = adapter.red_flush(issued.invoice_no, "demo red flush")
    print("red flush ->", red.red_invoice_no)
    print("red pdf bytes:", len(adapter.download(red.red_invoice_no, "pdf")))

    print("\n-- timeout drill --")
    mock2 = MockInvoiceProvider()
    delays = []
    strict = RetryingInvoiceAdapter(
        mock2,
        policy=RetryPolicy(max_retries=3, backoff_base=0.05, backoff_max=0.5, call_timeout=0.2),
        sleeper=delays.append,
    )
    mock2.inject("timeout", request_no="REQ-DEMO-0002", hang_seconds=3.0)
    try:
        strict.issue(sample_request("REQ-DEMO-0002"))
    except InvoiceError as error:
        payload: Dict[str, Any] = error.to_dict()
        print("code:", payload["code"])
        print("attempts:", payload.get("attempts"))
        print("message:", payload["message"])
    print("vendor calls:", mock2.issue_attempts, "| backoff waits:", [round(d, 3) for d in delays])

    print("\n-- rounding table (AC4) --")
    for index, line in enumerate(req.resolved_lines(), start=1):
        print(
            "line%02d amount=%d rate=%s tax=%d expected=%d"
            % (index, line.amount_cents, line.tax_rate, line.tax_cents, ROUNDING_EXPECTED[index - 1])
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
