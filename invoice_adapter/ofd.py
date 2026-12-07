# -*- coding: utf-8 -*-
"""Minimal OFD package writer.

OFD is a zip container (GB/T 33190). The mock returns a small but structurally
correct package: OFD.xml, Doc_0/Document.xml, Doc_0/Pages/Page_0/Content.xml
and the numeric tables. It is intentionally unsigned; a real vendor returns a
signed OFD with an SEAL signature.
"""
from __future__ import annotations

import io
import zipfile
from typing import Sequence, Tuple

OFD_NS = "http://www.ofdspec.org/2016"


def _money(cents: int) -> str:
    return "%d.%02d" % (cents // 100, cents % 100)


def build_ofd(
    invoice_no: str,
    issue_date: str,
    buyer_name: str,
    buyer_tax_id: str,
    rows: Sequence[Tuple[str, int, str, int]],
    amount_total_cents: int,
    tax_total_cents: int,
) -> bytes:
    """Return an OFD (zip) package as bytes."""
    buffer = io.BytesIO()
    ofd_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ofd:OFD xmlns:ofd="%s" Version="1.0" DocType="OFD">\n'
        "  <ofd:DocBody><ofd:DocInfo><ofd:DocID>%s</ofd:DocID>"
        "<ofd:Creator>invoice-adapter mock</ofd:Creator></ofd:DocInfo>"
        "<ofd:DocRoot>Doc_0/Document.xml</ofd:DocRoot></ofd:DocBody>\n"
        "</ofd:OFD>\n" % (OFD_NS, invoice_no)
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ofd:Document xmlns:ofd="%s">\n'
        "  <ofd:CommonData><ofd:MaxUnitID>1</ofd:MaxUnitID>"
        "<ofd:PageArea><ofd:PhysicalBox>0 0 210 297</ofd:PhysicalBox></ofd:PageArea>"
        "</ofd:CommonData>\n"
        "  <ofd:Pages><ofd:Page ID=\"1\" BaseLoc=\"Pages/Page_0/Content.xml\"/></ofd:Pages>\n"
        "</ofd:Document>\n" % OFD_NS
    )
    body_lines = [
        "Invoice No.: %s" % invoice_no,
        "Issue date: %s" % issue_date,
        "Buyer: %s" % buyer_name,
        "Buyer tax ID: %s" % buyer_tax_id,
    ]
    for item_name, amount_cents, rate_text, tax_cents in rows:
        body_lines.append(
            "%s | amount %s | rate %s | tax %s"
            % (item_name, _money(amount_cents), rate_text, _money(tax_cents))
        )
    body_lines.append("Total amount %s | total tax %s" % (_money(amount_total_cents), _money(tax_total_cents)))
    body_lines.append("Mock provider - not a lawful invoice.")
    text_objects = []
    y = 280
    for index, text in enumerate(body_lines, start=1):
        text_objects.append(
            '    <ofd:TextObject ID="%d" Boundary="20 %d 170 8" FontID="1" Size="10">'
            "<ofd:TextCode X=\"0\" Y=\"0\">%s</ofd:TextCode></ofd:TextObject>"
            % (index, y, _xml_escape(text))
        )
        y -= 10
    content_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ofd:Page xmlns:ofd="%s">\n'
        "  <ofd:Area><ofd:PhysicalBox>0 0 210 297</ofd:PhysicalBox></ofd:Area>\n"
        "  <ofd:Content>\n%s\n  </ofd:Content>\n"
        "</ofd:Page>\n" % (OFD_NS, "\n".join(text_objects))
    )
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr("OFD.xml", ofd_xml)
        package.writestr("Doc_0/Document.xml", document_xml)
        package.writestr("Doc_0/Pages/Page_0/Content.xml", content_xml)
        package.writestr("Doc_0/Res/Font_0.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<ofd:FontDef/>\n')
        package.writestr(
            "Doc_0/Tags/CustomTags.xml",
            '<?xml version="1.0" encoding="UTF-8"?>\n<ofd:CustomTags/>\n',
        )
    return buffer.getvalue()


def _xml_escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
