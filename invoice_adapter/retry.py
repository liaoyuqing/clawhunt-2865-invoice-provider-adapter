# -*- coding: utf-8 -*-
"""Retry, timeout and idempotency layer that wraps any InvoiceProvider.

Rules (aligned with the order):
  * exponential backoff, at most 3 retries (4 calls including the first);
  * only transport level failures are retried (timeout, unavailable);
  * every retry is bounded, so a broken vendor can never loop forever;
  * request_no is the idempotency key, both here and in the provider.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .errors import RETRYABLE_CODES, ErrorCode, InvoiceError
from .models import IssueRequest, IssueResult, QueryResult, RedFlushResult
from .protocol import InvoiceProvider
from .validation import validate_issue_request

HARD_MAX_RETRIES = 5


@dataclass
class RetryPolicy:
    """Bounded retry configuration. Defaults mirror the order text."""

    max_retries: int = 3
    backoff_base: float = 0.05
    backoff_factor: float = 2.0
    backoff_max: float = 2.0
    call_timeout: float = 3.0
    jitter: bool = False

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if self.max_retries > HARD_MAX_RETRIES:
            raise ValueError("max_retries must be <= %d" % HARD_MAX_RETRIES)
        if self.backoff_base < 0 or self.backoff_max < 0:
            raise ValueError("backoff values must be >= 0")
        if self.call_timeout <= 0:
            raise ValueError("call_timeout must be > 0")

    @property
    def max_attempts(self) -> int:
        return self.max_retries + 1

    def delay_for(self, retry_index: int, rng: Optional[Callable[[], float]] = None) -> float:
        """Seconds to sleep before retry number retry_index (1-based)."""
        raw = self.backoff_base * (self.backoff_factor ** max(0, retry_index - 1))
        delay = min(raw, self.backoff_max)
        if self.jitter and rng is not None:
            delay = delay * (0.5 + rng())
        return max(0.0, delay)


@dataclass
class CallRecord:
    """One provider call, kept for machine readable evidence."""

    method: str
    attempt: int
    ok: bool
    elapsed_ms: float
    error_code: Optional[str] = None
    sleep_ms: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "method": self.method,
            "attempt": self.attempt,
            "ok": self.ok,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "error_code": self.error_code,
            "sleep_before_next_ms": round(self.sleep_ms, 3),
        }


@dataclass
class _IdempotencyEntry:
    fingerprint: str
    result: IssueResult


class RetryingInvoiceAdapter:
    """Decorator that adds timeout, bounded retry and idempotency to a provider."""

    def __init__(
        self,
        provider: InvoiceProvider,
        policy: Optional[RetryPolicy] = None,
        *,
        sleeper: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        call_log_limit: int = 200,
    ) -> None:
        self.provider = provider
        self.policy = policy or RetryPolicy()
        self._sleep = sleeper
        self._clock = clock
        self._lock = threading.Lock()
        self._idempotent: Dict[str, _IdempotencyEntry] = {}
        self._log: List[CallRecord] = []
        self._log_limit = call_log_limit

    # ---------------------------------------------------------------- public API

    def issue(self, req: IssueRequest) -> IssueResult:
        """Validate, deduplicate on request_no, then call the provider with retry."""
        validate_issue_request(req)
        fingerprint = req.fingerprint()
        with self._lock:
            cached = self._idempotent.get(req.request_no)
        if cached is not None:
            if cached.fingerprint != fingerprint:
                raise InvoiceError(
                    ErrorCode.IDEMPOTENCY_CONFLICT,
                    "request_no already used with a different payload",
                    details={"request_no": req.request_no},
                )
            return cached.result.model_copy(update={"idempotent_replay": True})
        result = self._call("issue", self.provider.issue, req)
        with self._lock:
            existing = self._idempotent.get(req.request_no)
            if existing is None:
                self._idempotent[req.request_no] = _IdempotencyEntry(fingerprint, result)
            else:
                return existing.result.model_copy(update={"idempotent_replay": True})
        return result

    def query(self, request_no: str) -> QueryResult:
        return self._call("query", self.provider.query, request_no)

    def red_flush(self, invoice_no: str, reason: str) -> RedFlushResult:
        if not invoice_no:
            raise InvoiceError(ErrorCode.VALIDATION_ERROR, "invoice_no is required")
        if not (reason or "").strip():
            raise InvoiceError(ErrorCode.VALIDATION_ERROR, "reason is required for a red invoice")
        return self._call("red_flush", self.provider.red_flush, invoice_no, reason)

    def download(self, invoice_no: str, fmt: str = "pdf") -> bytes:
        return self._call("download", self.provider.download, invoice_no, fmt)

    # ---------------------------------------------------------------- internals

    def _record(self, record: CallRecord) -> None:
        with self._lock:
            self._log.append(record)
            if len(self._log) > self._log_limit:
                del self._log[0 : len(self._log) - self._log_limit]

    @property
    def call_log(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [record.as_dict() for record in self._log]

    def clear_call_log(self) -> None:
        with self._lock:
            self._log.clear()

    def _call_with_deadline(self, func: Callable[..., Any], *args: Any) -> Any:
        """Run func in a worker thread and enforce call_timeout."""
        started = self._clock()
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="invoice-call")
        try:
            future = executor.submit(func, *args)
            try:
                return future.result(timeout=self.policy.call_timeout)
            except FutureTimeout:
                future.cancel()
                raise InvoiceError(
                    ErrorCode.PROVIDER_TIMEOUT,
                    "provider call exceeded the %.3fs deadline" % self.policy.call_timeout,
                    details={"deadline_seconds": self.policy.call_timeout},
                )
        finally:
            executor.shutdown(wait=False)
            _ = started

    def _call(self, method: str, func: Callable[..., Any], *args: Any) -> Any:
        last_error: Optional[InvoiceError] = None
        attempts_made = 0
        for attempt in range(1, self.policy.max_attempts + 1):
            attempts_made = attempt
            started = self._clock()
            try:
                value = self._call_with_deadline(func, *args)
            except InvoiceError as error:
                elapsed = (self._clock() - started) * 1000.0
                last_error = error
                retryable = error.code in RETRYABLE_CODES
                sleep_seconds = 0.0
                if retryable and attempt < self.policy.max_attempts:
                    sleep_seconds = self.policy.delay_for(attempt)
                self._record(
                    CallRecord(
                        method=method,
                        attempt=attempt,
                        ok=False,
                        elapsed_ms=elapsed,
                        error_code=error.code.value,
                        sleep_ms=sleep_seconds * 1000.0,
                    )
                )
                if not retryable or attempt >= self.policy.max_attempts:
                    raise InvoiceError(
                        error.code,
                        error.message,
                        retryable=error.retryable,
                        details=dict(error.details),
                        attempts=attempts_made,
                    ) from None
                if sleep_seconds:
                    self._sleep(sleep_seconds)
                continue
            except Exception as exc:  # unexpected vendor bug: never retried
                elapsed = (self._clock() - started) * 1000.0
                self._record(
                    CallRecord(
                        method=method,
                        attempt=attempt,
                        ok=False,
                        elapsed_ms=elapsed,
                        error_code=ErrorCode.PROVIDER_REJECTED.value,
                    )
                )
                raise InvoiceError(
                    ErrorCode.PROVIDER_REJECTED,
                    "provider raised an unexpected %s" % type(exc).__name__,
                    retryable=False,
                    details={"type": type(exc).__name__, "message": str(exc)[:200]},
                    attempts=attempt,
                ) from exc
            elapsed = (self._clock() - started) * 1000.0
            self._record(CallRecord(method=method, attempt=attempt, ok=True, elapsed_ms=elapsed))
            return value
        if last_error is not None:  # pragma: no cover - defensive
            raise last_error
        raise InvoiceError(ErrorCode.PROVIDER_UNAVAILABLE, "no attempt was made")  # pragma: no cover
