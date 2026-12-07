# -*- coding: utf-8 -*-
"""Thin FastAPI surface over the adapter, used by the platform's billing module.

The service is intentionally small: it owns HTTP concerns (status codes, error
mapping) and delegates every business rule to invoice_adapter. A billing module
calls these endpoints; in this order they are the integration point for the
"回款与开票对接" workflow.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from invoice_adapter import (
    ErrorCode,
    InvoiceError,
    IssueRequest,
    build_adapter,
)

STATUS_BY_CODE = {
    ErrorCode.VALIDATION_ERROR: 400,
    ErrorCode.BUYER_TAX_ID_INVALID: 422,
    ErrorCode.BUYER_INFO_REQUIRED: 422,
    ErrorCode.LINE_INVALID: 422,
    ErrorCode.LINE_TAX_MISMATCH: 422,
    ErrorCode.IDEMPOTENCY_CONFLICT: 409,
    ErrorCode.REQUEST_NOT_FOUND: 404,
    ErrorCode.INVOICE_NOT_FOUND: 404,
    ErrorCode.NOT_ISSUED: 409,
    ErrorCode.ALREADY_RED_FLUSHED: 409,
    ErrorCode.FORMAT_UNSUPPORTED: 400,
    ErrorCode.CONFIG_ERROR: 500,
    ErrorCode.PROVIDER_TIMEOUT: 504,
    ErrorCode.PROVIDER_UNAVAILABLE: 503,
    ErrorCode.PROVIDER_REJECTED: 502,
}


def create_app(adapter: Optional[Any] = None) -> FastAPI:
    """Build the app. Tests pass an adapter; production builds from env."""
    app = FastAPI(title="invoice-adapter", version="1.0.0")
    app.state.adapter = adapter or build_adapter(env=dict(os.environ))
    app.state.adapter_owned = adapter is None

    @app.exception_handler(InvoiceError)
    async def _invoice_error_handler(request: Request, exc: InvoiceError) -> JSONResponse:
        return JSONResponse(status_code=STATUS_BY_CODE.get(exc.code, 500), content=exc.to_dict())

    @app.exception_handler(ValidationError)
    async def _pydantic_error_handler(request: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "code": ErrorCode.VALIDATION_ERROR.value,
                "message": "request payload failed model validation",
                "details": {"errors": exc.errors(include_url=False)},
            },
        )

    @app.exception_handler(RequestValidationError)
    async def _request_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "code": ErrorCode.VALIDATION_ERROR.value,
                "message": "request payload failed model validation",
                "details": {"errors": [
                    {"loc": list(item.get("loc", [])), "msg": str(item.get("msg", "")), "type": str(item.get("type", ""))}
                    for item in exc.errors()
                ]},
            },
        )

    @app.get("/healthz")
    def healthz() -> Dict[str, Any]:
        provider = type(app.state.adapter.provider).__name__
        return {"status": "ok", "provider": provider, "version": "1.0.0"}

    @app.post("/api/invoices")
    def issue(payload: Dict[str, Any]) -> JSONResponse:
        req = IssueRequest.model_validate(payload)
        result = app.state.adapter.issue(req)
        return JSONResponse(status_code=202 if result.status.value == "processing" else 200, content=result.model_dump(mode="json"))

    @app.get("/api/invoices/{request_no}")
    def query(request_no: str) -> Dict[str, Any]:
        return app.state.adapter.query(request_no).model_dump(mode="json")

    @app.post("/api/invoices/{invoice_no}/red-flush")
    def red_flush(invoice_no: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        reason = str(payload.get("reason") or "")
        return app.state.adapter.red_flush(invoice_no, reason).model_dump(mode="json")

    @app.get("/api/invoices/{invoice_no}/file")
    def download(invoice_no: str, format: str = Query(default="pdf")) -> Response:
        data = app.state.adapter.download(invoice_no, format)
        media = "application/pdf" if format.lower() == "pdf" else "application/ofd"
        return Response(
            content=data,
            media_type=media,
            headers={"content-disposition": 'attachment; filename="%s.%s"' % (invoice_no, format.lower())},
        )

    return app


app = create_app()
