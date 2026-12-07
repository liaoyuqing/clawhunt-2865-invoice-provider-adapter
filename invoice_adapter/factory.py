# -*- coding: utf-8 -*-
"""Provider selection through the environment variable INVOICE_PROVIDER.

Supported values:
    mock   (default) - the local MockInvoiceProvider
    http             - HttpInvoiceProvider, any vendor speaking the same JSON contract

Unknown values raise a configuration error naming the variable, so a typo
fails fast at boot instead of silently issuing through the mock in production.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, Optional

from .errors import ErrorCode, InvoiceError
from .http_provider import HttpInvoiceProvider
from .mock import MockInvoiceProvider
from .protocol import InvoiceProvider
from .retry import RetryPolicy, RetryingInvoiceAdapter

PROVIDER_ENV = "INVOICE_PROVIDER"
BASE_URL_ENV = "INVOICE_BASE_URL"
TOKEN_ENV = "INVOICE_API_TOKEN"
TIMEOUT_ENV = "INVOICE_HTTP_TIMEOUT"
RETRIES_ENV = "INVOICE_MAX_RETRIES"
BACKOFF_ENV = "INVOICE_BACKOFF_BASE"

BUILDERS: Dict[str, Callable[[Dict[str, Any]], InvoiceProvider]] = {}


def register_provider(name: str, builder: Callable[[Dict[str, Any]], InvoiceProvider]) -> None:
    """Let a vendor module plug itself in without touching this file."""
    BUILDERS[name.strip().lower()] = builder


def build_provider(name: str, *, env: Optional[Dict[str, str]] = None, provider_options: Optional[Dict[str, Any]] = None) -> InvoiceProvider:
    """Build one provider by name. Kept separate from env reading for testability."""
    env_map = dict(os.environ if env is None else env)
    options = dict(provider_options or {})
    key = (name or "").strip().lower() or "mock"  # blank env means "use the default"
    builtin = key == "mock"
    if builtin:
        return MockInvoiceProvider(**options)
    if key == "http":
        missing = [var for var in (BASE_URL_ENV, TOKEN_ENV) if not env_map.get(var)]
        if missing:
            raise InvoiceError(
                ErrorCode.CONFIG_ERROR,
                "http provider requires %s" % ", ".join(missing),
                retryable=False,
                details={"missing_env": missing},
            )
        return HttpInvoiceProvider(
            base_url=env_map[BASE_URL_ENV],
            token=env_map[TOKEN_ENV],
            timeout=float(options.pop("timeout", env_map.get(TIMEOUT_ENV, "10"))),
            **options,
        )
    if key in BUILDERS:
        return BUILDERS[key](options)
    raise InvoiceError(
        ErrorCode.CONFIG_ERROR,
        "unknown %s=%r; expected one of: mock, http, %s"
        % (PROVIDER_ENV, name, ", ".join(sorted(BUILDERS)) or "<none registered>"),
        retryable=False,
        details={"env": PROVIDER_ENV, "value": name},
    )


def build_adapter(
    *,
    env: Optional[Dict[str, str]] = None,
    provider_options: Optional[Dict[str, Any]] = None,
    policy: Optional[RetryPolicy] = None,
    sleeper: Optional[Callable[[float], None]] = None,
) -> RetryingInvoiceAdapter:
    """Read INVOICE_PROVIDER (plus retry knobs) and return a ready adapter."""
    env_map = dict(os.environ if env is None else env)
    provider = build_provider(env_map.get(PROVIDER_ENV, "mock"), env=env_map, provider_options=provider_options)
    effective = policy or RetryPolicy(
        max_retries=int(env_map.get(RETRIES_ENV, "3")),
        backoff_base=float(env_map.get(BACKOFF_ENV, "0.05")),
    )
    kwargs: Dict[str, Any] = {"policy": effective}
    if sleeper is not None:
        kwargs["sleeper"] = sleeper
    return RetryingInvoiceAdapter(provider, **kwargs)


def provider_name(env: Optional[Dict[str, str]] = None) -> str:
    env_map = dict(os.environ if env is None else env)
    return env_map.get(PROVIDER_ENV, "mock").strip().lower()
