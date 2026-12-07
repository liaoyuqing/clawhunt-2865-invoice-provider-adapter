# -*- coding: utf-8 -*-
"""Environment driven provider selection (INVOICE_PROVIDER)."""
from __future__ import annotations

import pytest
import httpx

from invoice_adapter import (
    ErrorCode,
    HttpInvoiceProvider,
    InvoiceError,
    MockInvoiceProvider,
    RetryPolicy,
    RetryingInvoiceAdapter,
    build_adapter,
    build_provider,
    provider_name,
    register_provider,
)
from invoice_adapter.factory import BACKOFF_ENV, BASE_URL_ENV, PROVIDER_ENV, RETRIES_ENV, TOKEN_ENV


class TestSelection:
    def test_default_is_mock(self) -> None:
        assert provider_name({}) == "mock"
        assert isinstance(build_provider("mock", env={}), MockInvoiceProvider)

    def test_env_selects_mock(self) -> None:
        adapter = build_adapter(env={PROVIDER_ENV: "mock"}, sleeper=lambda _: None)
        assert isinstance(adapter, RetryingInvoiceAdapter)
        assert isinstance(adapter.provider, MockInvoiceProvider)

    def test_env_is_case_insensitive_and_trimmed(self) -> None:
        adapter = build_adapter(env={PROVIDER_ENV: "  MOCK  "}, sleeper=lambda _: None)
        assert isinstance(adapter.provider, MockInvoiceProvider)

    def test_unknown_provider_is_a_config_error(self) -> None:
        with pytest.raises(InvoiceError) as info:
            build_mock_or_raise("acme-invoice")
        assert info.value.code is ErrorCode.CONFIG_ERROR
        assert "INVOICE_PROVIDER" in info.value.message
        assert info.value.retryable is False

    def test_http_provider_requires_base_url_and_token(self) -> None:
        with pytest.raises(InvoiceError) as info:
            build_provider("http", env={BASE_URL_ENV: "https://vendor.example.invalid"})
        assert info.value.code is ErrorCode.CONFIG_ERROR
        assert info.value.details["missing_env"] == [TOKEN_ENV]

    def test_http_provider_builds_when_env_is_complete(self) -> None:
        provider = build_provider(
            "http",
            env={BASE_URL_ENV: "https://vendor.example.invalid", TOKEN_ENV: "dummy-token"},
            provider_options={"transport": httpx.MockTransport(lambda request: httpx.Response(200, json={}))},
        )
        assert isinstance(provider, HttpInvoiceProvider)
        provider.close()

    def test_retry_knobs_come_from_env(self) -> None:
        adapter = build_adapter(
            env={PROVIDER_ENV: "mock", RETRIES_ENV: "2", BACKOFF_ENV: "0.01"},
            sleeper=lambda _: None,
        )
        assert adapter.policy.max_retries == 2
        assert adapter.policy.backoff_base == pytest.approx(0.01)

    def test_registered_vendor_name_is_usable(self) -> None:
        register_provider("acme-test", lambda options: MockInvoiceProvider())
        try:
            provider = build_provider("acme-test", env={})
            assert isinstance(provider, MockInvoiceProvider)
        finally:
            from invoice_adapter.factory import BUILDERS

            BUILDERS.pop("acme-test", None)


def build_mock_or_raise(name: str):
    return build_provider(name, env={})


class TestOfflineReadme:
    """Guard the no-network and no-third-party-SDK promises."""

    def test_provider_modules_import_only_httpx(self) -> None:
        import pathlib
        import re

        root = pathlib.Path(__file__).resolve().parents[1] / "invoice_adapter"
        imports = set()
        for path in root.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            imports.update(re.findall(r"^\s*(?:from|import)\s+([A-Za-z_][\w.]*)", text, re.MULTILINE))
        top_level = {name.split(".")[0] for name in imports}
        third_party = top_level - {
            "__future__",
            "abc",
            "concurrent",
            "dataclasses",
            "datetime",
            "decimal",
            "enum",
            "hashlib",
            "io",
            "json",
            "os",
            "re",
            "threading",
            "time",
            "typing",
            "uuid",
            "zipfile",
            "zlib",
            "httpx",
            "pydantic",
            "invoice_adapter",
        }
        assert third_party == set(), "unexpected imports: %s" % sorted(third_party)
