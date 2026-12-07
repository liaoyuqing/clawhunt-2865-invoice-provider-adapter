# -*- coding: utf-8 -*-
"""Shared fixtures. Every test runs fully offline."""
from __future__ import annotations

from typing import List

import pytest

from invoice_adapter import MockInvoiceProvider, RetryPolicy, RetryingInvoiceAdapter
from invoice_adapter.samples import sample_request


class RecordingSleeper:
    """Records requested backoff delays instead of sleeping."""

    def __init__(self) -> None:
        self.delays: List[float] = []

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)

    @property
    def total(self) -> float:
        return sum(self.delays)


@pytest.fixture()
def sleeper() -> RecordingSleeper:
    return RecordingSleeper()


@pytest.fixture()
def mock() -> MockInvoiceProvider:
    return MockInvoiceProvider()


@pytest.fixture()
def adapter(mock: MockInvoiceProvider, sleeper: RecordingSleeper) -> RetryingInvoiceAdapter:
    policy = RetryPolicy(max_retries=3, backoff_base=0.05, call_timeout=0.5)
    return RetryingInvoiceAdapter(mock, policy=policy, sleeper=sleeper)


@pytest.fixture()
def request_factory():
    return sample_request
