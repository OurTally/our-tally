"""One error format for the whole API: application/problem+json with a stable `code`.
Raise `Problem(409, "form_replaced", "IEBC replaced this form.")` from anywhere in a request."""
import logging
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg import DataError, OperationalError
from psycopg.errors import UntranslatableCharacter
from starlette.exceptions import HTTPException

SAFE = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
        "X-Robots-Tag": "noindex"}  # no search engine may show us before launch
SCHEMA = {
    "type": "object", "required": ["type", "title", "status", "code", "detail"],
    "properties": {
        "type": {"type": "string"}, "title": {"type": "string"}, "status": {"type": "integer"},
        "code": {"type": "string", "description": "Stable, for programs. The texts may change."},
        "detail": {"type": "string", "description": "Plain words, for people."},
        "fields": {"type": "array", "description": "Only with `invalid_request`.", "items": {
            "type": "object", "properties": {"field": {"type": "string"}, "reason": {"type": "string"}}}},
    },
}
DOCUMENTED: dict[int | str, dict[str, Any]] = {"default": {
    "description": "Every error. 429 and 503 say in Retry-After how many seconds to wait.",
    "content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}}}}
LOST = ("08", "53300", "57P01", "57P02", "57P03")  # connection trouble, no connection free, or the server is stopping

log = logging.getLogger("ourtally")


class Problem(HTTPException):
    def __init__(
        self, status: int, code: str, detail: str, headers: dict[str, str] | None = None, **extra: Any
    ) -> None:
        super().__init__(status, detail, headers)
        self.code, self.extra = code, extra


def problem_response(p: Problem) -> JSONResponse:
    body = {"type": "about:blank", "title": HTTPStatus(p.status_code).phrase, "status": p.status_code,
            "code": p.code, "detail": p.detail, **p.extra}
    return JSONResponse(body, p.status_code, {**SAFE, **(p.headers or {})}, media_type="application/problem+json")


def as_problem(e: HTTPException) -> Problem:
    """Also takes HTTPException(status, {"code": ..., "message": ...}), as app/tasks.py and app/limits.py raise."""
    if isinstance(e, Problem):
        return e
    detail: Any = e.detail
    code, text = HTTPStatus(e.status_code).name.lower(), detail
    if isinstance(detail, dict):
        code, text = detail.get("code", code), detail.get("message", "")
    return Problem(e.status_code, code, str(text), dict(e.headers or {}))


def lost_database(e: Exception) -> bool:
    """Is the database gone, rather than the query wrong? Without a connection there is no code from the server."""
    return isinstance(e, OperationalError) and (e.sqlstate is None or e.sqlstate.startswith(LOST))


def failure(method: str, path: str, e: Exception) -> JSONResponse:
    if lost_database(e):
        log.error("%s %s: the database does not answer: %s", method, path, type(e).__name__)
        return problem_response(Problem(503, "not_available", "The site is not available for a moment. Please try again.",
                                        {"Retry-After": "10"}))
    log.error("%s %s failed", method, path, exc_info=e)
    return problem_response(Problem(500, "internal_error", "Something went wrong on our side."))


def install(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    def http_error(_: Request, e: HTTPException) -> JSONResponse:
        return problem_response(as_problem(e))

    @app.exception_handler(RequestValidationError)
    def invalid(_: Request, e: RequestValidationError) -> JSONResponse:
        fields = [{"field": ".".join(str(x) for x in i["loc"]), "reason": i["msg"]} for i in e.errors()]
        return problem_response(Problem(422, "invalid_request", "Some fields are not valid.", fields=fields))

    @app.exception_handler(DataError)
    def not_text(request: Request, e: DataError) -> JSONResponse:
        if "NUL" not in str(e) and not isinstance(e, UntranslatableCharacter):
            return crashed(request, e)
        return problem_response(Problem(422, "invalid_request", "The request holds a character that is not allowed."))

    @app.exception_handler(OperationalError)
    def database_trouble(request: Request, e: OperationalError) -> JSONResponse:
        return failure(request.method, request.url.path, e)

    @app.exception_handler(Exception)
    def crashed(request: Request, e: Exception) -> JSONResponse:
        return failure(request.method, request.url.path, e)
