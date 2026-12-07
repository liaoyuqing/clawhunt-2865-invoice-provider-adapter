# -*- coding: utf-8 -*-
"""Optional structural check of the mock PDF/OFD with external readers.

Requires no dependency of the package itself: if pypdf is not installed the
check reports SKIP and exits 0, because it is corroboration, not a build gate.

Usage:
    python scripts/pdf_check.py
"""
from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invoice_adapter import MockInvoiceProvider  # noqa: E402
from invoice_adapter.samples import sample_request  # noqa: E402


def main() -> int:
    mock = MockInvoiceProvider()
    req = sample_request("REQ-PDFCHK-01")
    issued = mock.issue(req)
    pdf = mock.download(issued.invoice_no, "pdf")
    ofd = mock.download(issued.invoice_no, "ofd")

    print("invoice_no:", issued.invoice_no)
    print("pdf bytes:", len(pdf), "ofd bytes:", len(ofd))

    with zipfile.ZipFile(io.BytesIO(ofd)) as package:
        bad = package.testzip()
        print("ofd zip integrity:", "ok" if bad is None else "broken entry %s" % bad)
        print("ofd entries:", ", ".join(sorted(package.namelist())))

    try:
        from pypdf import PdfReader
    except ImportError:
        print("pypdf: SKIP (not installed) - pdf signature and xref checked by tests instead")
        return 0

    reader = PdfReader(io.BytesIO(pdf))
    text = reader.pages[0].extract_text() or ""
    print("pdf pages:", len(reader.pages))
    print("pdf text chars:", len(text))
    print("pdf contains invoice no:", issued.invoice_no in text)
    print("pdf first line:", text.splitlines()[0] if text else "<empty>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
