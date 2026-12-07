# -*- coding: utf-8 -*-
"""Fictional sample data. No real company or person is represented.

Every buyer tax id below is a valid 18-char unified social credit code with a
correct checksum, generated from made-up bodies, so vendor-side format checks
pass while the entity itself does not exist.
"""
from __future__ import annotations

from decimal import Decimal
from typing import List

from .models import BuyerInfo, InvoiceLine, InvoiceType, IssueRequest, ReceiveMethod
from .validation import uscc_check_char


def make_tax_id(body17: str) -> str:
    """Complete a 17-character body with its checksum character."""
    if len(body17) != 17:
        raise ValueError("body17 must be 17 characters")
    return body17 + uscc_check_char(body17)


# Ten detail lines used by the rounding acceptance case (AC4).
# (item_name, tax_code, quantity, unit_price_cents, tax_rate)
ROUNDING_CASES = [
    ("会员场地服务费", "3040801010000000000", Decimal("1"), 33333, Decimal("0.06")),
    ("会议场地租赁", "3040802010000000000", Decimal("2"), 12550, Decimal("0.09")),
    ("企业咨询服务", "3040401010000000000", Decimal("1"), 999, Decimal("0.06")),
    ("培训服务", "3070101000000000000", Decimal("3.5"), 12800, Decimal("0.03")),
    ("展览服务", "3040803010000000000", Decimal("1"), 1, Decimal("0.13")),
    ("物业管理服务", "3040804010000000000", Decimal("12"), 4580, Decimal("0.06")),
    ("餐饮服务", "3070401000000000000", Decimal("5"), 3333, Decimal("0.06")),
    ("广告服务", "3040301000000000000", Decimal("1"), 66666, Decimal("0.06")),
    ("仓储服务", "3040805010000000000", Decimal("7"), 1501, Decimal("0.09")),
    ("技术服务", "3040201000000000000", Decimal("1"), 77777, Decimal("0.13")),
]

# Expected tax in cents for each row above, computed here by hand from
# amount = quantity x unit price and tax = round_half_up(amount x rate).
ROUNDING_EXPECTED = [2000, 2259, 60, 1344, 0, 3298, 1000, 4000, 946, 10111]


def sample_buyer(*, complete: bool = True) -> BuyerInfo:
    tax_id = make_tax_id("91350211M000ABCDE")
    if not complete:
        return BuyerInfo(name="样例会员企业甲", tax_id=tax_id)
    return BuyerInfo(
        name="样例会员企业甲",
        tax_id=tax_id,
        address="样例市样例区样例路 1 号",
        phone="0000-0000000",
        bank_name="样例银行样例支行",
        bank_account="6222000000000000",
    )


def sample_lines() -> List[InvoiceLine]:
    return [
        InvoiceLine(
            item_name=name,
            tax_code=code,
            quantity=quantity,
            unit_price_cents=price,
            tax_rate=rate,
        )
        for name, code, quantity, price, rate in ROUNDING_CASES
    ]


def sample_request(
    request_no: str = "REQ20261207001",
    *,
    invoice_type: InvoiceType = InvoiceType.DIGITAL_GENERAL,
    complete_buyer: bool = True,
) -> IssueRequest:
    return IssueRequest(
        request_no=request_no,
        invoice_type=invoice_type,
        buyer=sample_buyer(complete=complete_buyer),
        lines=sample_lines(),
        remark="样例备注：仅用于联调",
        receive=ReceiveMethod.DOWNLOAD,
    )
