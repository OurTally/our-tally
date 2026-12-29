"""The API. `uvicorn app.main:app`."""
import importlib
import importlib.util
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI
from psycopg import OperationalError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import auth, errors, health
from app.config import settings
from app.db import tx
from app.errors import Problem, problem_response
from app.idempotency import once

settings.ready_for_the_public()
KB = 1024


def body_rules(method: str, path: str) -> tuple[int, str | None]:
    """(largest body, the scope a token must have before we read it). Only the scraper may send large bodies."""
    if method == "POST" and path == "/forms":
        return 16 * KB * KB, "forms:write"  # a 15 MB form plus the rest of the upload
    if method == "PUT" and path.startswith("/elections/"):
        return 4 * KB * KB, "setup:write"  # 5,000 rows of setup
    return 64 * KB, None


def too_large() -> Problem:
    return Problem(413, "too_large", "The request is larger than we accept.")


def cross_site(headers: Headers) -> bool:
    """True when a browser request that changes data did not clearly come from our own pages."""
    origin, site = headers.get("origin"), headers.get("sec-fetch-site")
    if origin is None and site is None:
        return "cookie" in headers  # no cookie and no browser headers: a program, such as the scraper
    return origin not in (None, own_origin()) or site not in (None, "same-origin")


def own_origin() -> str:
    url = urlsplit(settings.site_url)
    return f"{url.scheme}://{url.netloc}".lower()


# Still open during maintenance, so that an admin can sign in and end it.
MAINTENANCE = {"/admin/settings", "/staff/session", "/staff/session/options"}


def closed_for_maintenance(path: str) -> bool:
    with tx() as c:
        row = c.execute("SELECT value FROM settings WHERE key = 'maintenance_on'").fetchone()
    return path not in MAINTENANCE and row is not None and row["value"] is True


class Guard:
    """Before any route runs: refuses cross-site changes, changes during maintenance and oversized bodies, and runs a
    change that is sent again only once. Every reply gets nosniff, and no-store unless its route says it may be kept."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def safely(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in errors.SAFE.items():
                    headers.setdefault(name, value)
            await send(message)

        if scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, safely)
        try:
            await self.change(scope, receive, safely)
        except Problem as refused:
            await problem_response(refused)(scope, receive, safely)
        except OperationalError as e:
            await errors.failure(scope["method"], scope["path"], e)(scope, receive, safely)

    async def change(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        if cross_site(headers):
            raise Problem(403, "cross_site", "This change must be sent from our own site.")
        if await run_in_threadpool(closed_for_maintenance, scope["path"]):
            raise Problem(503, "maintenance", "We are working on the site. You can still read the results. Please try again soon.",
                          {"Retry-After": "300"})
        allowed, needed = body_rules(scope["method"], scope["path"])
        if needed:
            await run_in_threadpool(auth.client_of, headers.get("authorization", ""), needed)
        length = headers.get("content-length", "0")
        if not length.isdigit() or int(length) > allowed:
            raise too_large()
        seen = 0

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > allowed:
                raise too_large()
            return message

        await once(self.app, scope, counted, send)


class Api(FastAPI):
    def openapi(self) -> dict[str, Any]:
        found = super().openapi()
        found["components"]["schemas"]["Problem"] = errors.SCHEMA
        return found


# No /docs or /redoc: their pages load scripts from another site, next to our admin page.
app = Api(title="OurTally", description="Independent and crowd-checked. Not official and not linked to IEBC.",
          docs_url=None, redoc_url=None, responses=errors.DOCUMENTED)
errors.install(app)
app.add_middleware(Guard)


@app.get("/healthz")  # before the web pages, which answer every other address that a browser opens
def healthz() -> dict[str, bool]:
    """For uptime checks. It says nothing about storage, so trouble there never restarts the site."""
    if not health.alive():
        raise Problem(503, "not_available", "The database does not answer.")
    return {"ok": True}


app.include_router(auth.router)
for name in ("setup", "uploads", "public", "stream", "spread", "leaders", "performance", "places", "forms", "comparisons", "reports", "open_data",
             "helpers", "notifications", "leaderboard", "shared", "moderation", "staff", "corrections", "officer_remarks", "admin", "choosing",
             "party_pages", "pages", "search", "web"):
    if importlib.util.find_spec(f"app.routes.{name}"):  # an error inside a module that exists is not hidden
        app.include_router(importlib.import_module(f"app.routes.{name}").router)
