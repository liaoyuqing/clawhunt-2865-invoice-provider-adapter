# -*- coding: utf-8 -*-
"""MockInvoiceProvider tests: all four methods, success and failure branches.

AC1 is satisfied here: issue / query / red_flush / download each have at least
one success case and at least one failure case, and every failure asserts the
exact error code (never just "it raised").
"""
from __future__ import annotations

import io
import zlib
import zipfile

import pytest

from invoice_adapter import (
    BuyerInfo,
    ErrorCode,
    InvoiceError,
    InvoiceStatus,
    InvoiceType,
    IssueRequest,
    MockInvoiceProvider,
    ProviderInfo,
)
from invoice_adapter.samples import make_tax_id, sample_request


def _issued(mock: MockInvoiceProvider, request_no: str = "REQ-MOCK-0001"):
    req = sample_request(request_no)
    result = mock.issue(req)
    mock.query(request_no)
    return req, result


class TestProtocolSurface:
    def test_mock_satisfies_the_protocol(self, mock: MockInvoiceProvider) -> None:
        for method in ("issue", "query", "red_flush", "download"):
            assert callable(getattr(mock, method, None)), method
        assert ProviderInfo(name="mock").supports_ofd is True

    def test_all_four_methods_are_public(self, mock: MockInvoiceProvider) -> None:
        names = {name for name in dir(mock) if not name.startswith("_")}
        assert {"issue", "query", "red_flush", "download"} <= names


class TestIssueSuccess:
    def test_general_invoice_is_issued_immediately(self, mock: MockInvoiceProvider) -> None:
        req = sample_request("REQ-MOCK-0001")
        result = mock.issue(req)
        assert result.request_no == "REQ-MOCK-0001"
        assert result.status is InvoiceStatus.ISSUED
        assert result.invoice_no and result.invoice_no.startswith("MOCK")
        assert result.issue_date
        assert result.pdf_url.endswith(".pdf")
        assert result.ofd_url.endswith(".ofd")
        assert result.idempotent_replay is False

    def test_special_invoice_issues(self, mock: MockInvoiceProvider) -> None:
        req = sample_request("REQ-MOCK-0002", invoice_type=InvoiceType.DIGITAL_SPECIAL)
        result = mock.issue(req)
        assert result.status is InvoiceStatus.ISSUED
        assert mock.record_for("REQ-MOCK-0002").invoice_type == "digital_special"

    def test_polling_mode_starts_processing(self) -> None:
        mock = MockInvoiceProvider(polls_until_issued=2)
        result = mock.issue(sample_request("REQ-MOCK-0003"))
        assert result.status is InvoiceStatus.PROCESSING
        assert result.invoice_no is None

    def test_totals_carry_resolved_amounts(self, mock: MockInvoiceProvider) -> None:
        req, _ = _issued(mock)
        record = mock.record_for(req.request_no)
        assert record.amount_total_cents == req.totals_cents()["amount_total_cents"]
        assert record.tax_total_cents == req.totals_cents()["tax_total_cents"]


class TestIssueFailure:
    def test_bad_tax_id_rejected_by_vendor(self, mock: MockInvoiceProvider) -> None:
        req = sample_request("REQ-MOCK-0101")
        broken = req.model_copy(
            update={"buyer": BuyerInfo(name="样例企业", tax_id=make_tax_id("91350211M000ABCDE")[:-1] + "0")}
        )
        with pytest.raises(InvoiceError) as info:
            mock.issue(broken)
        assert info.value.code is ErrorCode.BUYER_TAX_ID_INVALID
        assert info.value.code_value == "INVOICE_BUYER_TAX_ID_INVALID"

    def test_injected_tax_id_fault(self, mock: MockInvoiceProvider) -> None:
        mock.inject("tax_id_invalid", request_no="REQ-MOCK-0102", times=1)
        with pytest.raises(InvoiceError) as info:
            mock.issue(sample_request("REQ-MOCK-0102"))
        assert info.value.code is ErrorCode.BUYER_TAX_ID_INVALID

    def test_idempotency_conflict_on_changed_payload(self, mock: MockInvoiceProvider) -> None:
        req, _ = _issued(mock, "REQ-MOCK-0103")
        changed = req.model_copy(
            update={"lines": [req.lines[0].model_copy(update={"unit_price_cents": 100})] + req.lines[1:]}
        )
        with pytest.raises(InvoiceError) as info:
            mock.issue(changed)
        assert info.value.code is ErrorCode.IDEMPOTENCY_CONFLICT

    def test_rejected_fault(self, mock: MockInvoiceProvider) -> None:
        mock.inject("rejected", request_no="REQ-MOCK-0104")
        with pytest.raises(InvoiceError) as info:
            mock.issue(sample_request("REQ-MOCK-0104"))
        assert info.value.code is ErrorCode.PROVIDER_REJECTED
        assert info.value.retryable is False

    def test_unavailable_fault_is_retryable(self, mock: MockInvoiceProvider) -> None:
        mock.inject("unavailable", request_no="REQ-MOCK-0105")
        with pytest.raises(InvoiceError) as info:
            mock.issue(sample_request("REQ-MOCK-0105"))
        assert info.value.code is ErrorCode.PROVIDER_UNAVAILABLE
        assert info.value.retryable is True


class TestQuery:
    def test_query_issued_returns_documents(self, mock: MockInvoiceProvider) -> None:
        req = sample_request("REQ-MOCK-0201")
        mock.issue(req)
        result = mock.query(req.request_no)
        assert result.status is InvoiceStatus.ISSUED
        assert result.invoice_no == mock.record_for(req.request_no).invoice_no
        assert result.pdf_url and result.ofd_url
        assert result.error_code is None

    def test_query_polls_through_processing(self) -> None:
        mock = MockInvoiceProvider(polls_until_issued=2)
        req = sample_request("REQ-MOCK-0202")
        mock.issue(req)
        first = mock.query(req.request_no)
        second = mock.query(req.request_no)
        third = mock.query(req.request_no)
        assert first.status is InvoiceStatus.PROCESSING
        assert second.status is InvoiceStatus.PROCESSING
        assert third.status is InvoiceStatus.ISSUED
        assert first.query_count == 1 and third.query_count == 3

    def test_query_unknown_request_fails(self, mock: MockInvoiceProvider) -> None:
        with pytest.raises(InvoiceError) as info:
            mock.query("REQ-DOES-NOT-EXIST")
        assert info.value.code is ErrorCode.REQUEST_NOT_FOUND

    def test_query_timeout_fault(self, mock: MockInvoiceProvider) -> None:
        req = sample_request("REQ-MOCK-0203")
        mock.issue(req)
        mock.inject("raise_timeout", request_no=req.request_no)
        with pytest.raises(InvoiceError) as info:
            mock.query(req.request_no)
        assert info.value.code is ErrorCode.PROVIDER_TIMEOUT


class TestRedFlush:
    def test_red_flush_success(self, mock: MockInvoiceProvider) -> None:
        req = sample_request("REQ-MOCK-0301")
        issued = mock.issue(req)
        mock.query(req.request_no)
        result = mock.red_flush(issued.invoice_no, "金额有误，需作废重开")
        assert result.invoice_no == issued.invoice_no
        assert result.red_invoice_no != issued.invoice_no
        assert result.reason == "金额有误，需作废重开"
        assert result.status is InvoiceStatus.ISSUED
        assert mock.query(req.request_no).red_flushed is True

    def test_red_flush_twice_fails(self, mock: MockInvoiceProvider) -> None:
        req, issued = _issued(mock, "REQ-MOCK-0302")
        mock.red_flush(issued.invoice_no, "重复申请")
        with pytest.raises(InvoiceError) as info:
            mock.red_flush(issued.invoice_no, "重复申请")
        assert info.value.code is ErrorCode.ALREADY_RED_FLUSHED

    def test_red_flush_unknown_invoice_fails(self, mock: MockInvoiceProvider) -> None:
        with pytest.raises(InvoiceError) as info:
            mock.red_flush("MOCK00000000000000", "无此票")
        assert info.value.code is ErrorCode.INVOICE_NOT_FOUND

    def test_red_flush_empty_reason_fails(self, mock: MockInvoiceProvider) -> None:
        req, issued = _issued(mock, "REQ-MOCK-0303")
        with pytest.raises(InvoiceError) as info:
            mock.red_flush(issued.invoice_no, "   ")
        assert info.value.code is ErrorCode.VALIDATION_ERROR
        assert "reason" in info.value.message

    def test_red_flush_before_issue_fails(self) -> None:
        mock = MockInvoiceProvider(polls_until_issued=5)
        req = sample_request("REQ-MOCK-0304")
        mock.issue(req)
        reserved = mock.record_for(req.request_no).invoice_no
        with pytest.raises(InvoiceError) as info:
            mock.red_flush(reserved, "未开先红")
        assert info.value.code is ErrorCode.NOT_ISSUED

    def test_red_flush_timeout_fault(self, mock: MockInvoiceProvider) -> None:
        req, issued = _issued(mock, "REQ-MOCK-0305")
        mock.inject("raise_timeout", request_no=issued.invoice_no, times=1)
        with pytest.raises(InvoiceError) as info:
            mock.red_flush(issued.invoice_no, "超时注入")
        assert info.value.code is ErrorCode.PROVIDER_TIMEOUT
        mock.red_flush(issued.invoice_no, "注入已消耗，正常申请")


class TestDownload:
    def test_download_pdf_is_a_valid_pdf(self, mock: MockInvoiceProvider) -> None:
        req, issued = _issued(mock, "REQ-MOCK-0401")
        data = mock.download(issued.invoice_no, "pdf")
        assert data.startswith(b"%PDF-1.7")
        assert data.rstrip().endswith(b"%%EOF")
        assert b"startxref" in data

    def test_pdf_xref_offsets_point_at_objects(self, mock: MockInvoiceProvider) -> None:
        _, issued = _issued(mock, "REQ-MOCK-0402")
        data = mock.download(issued.invoice_no, "pdf")
        marker = data.rindex(b"startxref")
        offset = int(data[marker + len(b"startxref"):].split(b"\n")[1].strip())
        assert data[offset:offset + 4] == b"xref"
        body = data[offset:]
        entries = [
            line for line in body.split(b"\n") if len(line) == 19 and line.endswith(b" n ")
        ]
        assert len(entries) == 6
        for index, entry in enumerate(entries, start=1):
            obj_offset = int(entry[:10])
            assert data[obj_offset:].startswith(b"%d 0 obj" % index)

    def test_pdf_content_stream_decompresses_to_text(self, mock: MockInvoiceProvider) -> None:
        req, issued = _issued(mock, "REQ-MOCK-0403")
        data = mock.download(issued.invoice_no, "pdf")
        start = data.index(b"stream\n") + len(b"stream\n")
        end = data.index(b"\nendstream", start)
        text = zlib.decompress(data[start:end]).decode("latin-1")
        assert text.startswith("BT")
        assert "ET" in text
        assert issued.invoice_no in text

    def test_download_ofd_is_a_zip_with_ofd_entries(self, mock: MockInvoiceProvider) -> None:
        _, issued = _issued(mock, "REQ-MOCK-0404")
        data = mock.download(issued.invoice_no, "ofd")
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            names = set(package.namelist())
        assert "OFD.xml" in names
        assert "Doc_0/Document.xml" in names
        assert "Doc_0/Pages/Page_0/Content.xml" in names

    def test_download_unknown_invoice_fails(self, mock: MockInvoiceProvider) -> None:
        with pytest.raises(InvoiceError) as info:
            mock.download("MOCK00000000000000", "pdf")
        assert info.value.code is ErrorCode.INVOICE_NOT_FOUND

    def test_download_bad_format_fails(self, mock: MockInvoiceProvider) -> None:
        _, issued = _issued(mock, "REQ-MOCK-0405")
        with pytest.raises(InvoiceError) as info:
            mock.download(issued.invoice_no, "xml")
        assert info.value.code is ErrorCode.FORMAT_UNSUPPORTED

    def test_download_before_issue_fails(self) -> None:
        mock = MockInvoiceProvider(polls_until_issued=3)
        req = sample_request("REQ-MOCK-0406")
        mock.issue(req)
        reserved = mock.record_for(req.request_no).invoice_no
        with pytest.raises(InvoiceError) as info:
            mock.download(reserved, "pdf")
        assert info.value.code is ErrorCode.NOT_ISSUED

    def test_download_red_invoice_is_available(self, mock: MockInvoiceProvider) -> None:
        req, issued = _issued(mock, "REQ-MOCK-0407")
        red = mock.red_flush(issued.invoice_no, "开票信息变更")
        data = mock.download(red.red_invoice_no, "pdf")
        assert data.startswith(b"%PDF-1.7")
        ofd = mock.download(red.red_invoice_no, "ofd")
        with zipfile.ZipFile(io.BytesIO(ofd)) as package:
            assert "OFD.xml" in package.namelist()
