"""FastAPI integration: RFC 9457 problem+json for every error response."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from services.common.errors import PROBLEM_JSON, DomainError, ProblemDetails
from services.common.logs import get_logger

log = get_logger(__name__)


def _response(problem: ProblemDetails) -> JSONResponse:
    return JSONResponse(
        status_code=problem.status,
        content=problem.model_dump(exclude_none=True),
        media_type=PROBLEM_JSON,
    )


async def _domain_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, DomainError):  # pragma: no cover - registered for DomainError only
        raise TypeError(type(exc).__name__)
    if exc.status >= 500:
        log.error("request.domain_error", problem=exc.slug, path=request.url.path)
    return _response(exc.to_problem(instance=request.url.path))


async def _validation_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):  # pragma: no cover
        raise TypeError(type(exc).__name__)
    # Report field locations and error types only. Input values may contain PHI.
    errors = [{"loc": list(e.get("loc", ())), "type": e.get("type")} for e in exc.errors()]
    return _response(
        ProblemDetails(
            type="https://som.health/problems/validation-failed",
            title="Validation failed",
            status=422,
            detail="Request body or parameters failed validation.",
            instance=request.url.path,
            errors=errors,
        )
    )


async def _http_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):  # pragma: no cover
        raise TypeError(type(exc).__name__)
    return _response(
        ProblemDetails(title=str(exc.detail), status=exc.status_code, instance=request.url.path)
    )


async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
    log.error("request.unhandled", error_type=type(exc).__name__, path=request.url.path)
    return _response(
        ProblemDetails(
            type="https://som.health/problems/internal-error",
            title="Internal error",
            status=500,
            instance=request.url.path,
        )
    )


def install_problem_handlers(app: FastAPI) -> None:
    """Register handlers so that every error response is ``application/problem+json``."""
    app.add_exception_handler(DomainError, _domain_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_handler)
    app.add_exception_handler(Exception, _unhandled_handler)
