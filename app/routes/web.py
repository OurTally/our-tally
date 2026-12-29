"""The website: plain HTML pages and their CSS and JS. The pages get all their data from the JSON API."""
import hashlib
import html
import re
from collections.abc import Mapping
from dataclasses import replace
from functools import lru_cache

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.routing import APIRoute
from starlette.routing import Match
from starlette.types import Scope

from app import menu, pages
from app.config import settings
from app.pages import Head
from app.small import small
from app.words import FILES, WEB, t, words

router = APIRouter(include_in_schema=False)

NOTHING: Mapping[str, str] = {}
TYPES = {".css": "text/css", ".js": "text/javascript", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp",
         ".ico": "image/x-icon", ".webmanifest": "application/manifest+json", ".woff2": "font/woff2"}
STATIC = {f"{p.relative_to(WEB)}": p for p in WEB.rglob("*") if p.suffix in TYPES}
VERSIONED = {n: p for n, p in STATIC.items() if p.suffix in (".js", ".css", ".json")}
FOREVER = "public, max-age=31536000, immutable"
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
          "font-src 'self'; manifest-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
BOT_CHECK = "https://challenges.cloudflare.com"
SECURITY = {
    "Content-Security-Policy": POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
PARTS = ("text/css", "text/javascript", "font/woff2", "image/webp", "image/png")
LEVELS = 50  # that people can share
TITLES = {  # pages for everyone have words of their own in web/text/en/search.js
    "station": "title.station", "form": "title.form", "compare": "title.compare", "review": "foot.reviewers", "admin": "title.admin",
    "names": "names.title", "parties": "party.title", "missing": "missing.title", "home": "home.title",
}
SEARCHED = ("faq", "find", "corrections", "downloads", "by-elections")  # with the results pages, all that search engines may show
NOW = {"home": "/", "upcoming": "/", "station": "/find", "form": "/find", "compare": "/find"}  # the menu entry each page belongs to


def version() -> str:
    """Stands for all our scripts, styles and texts together. A page asks for /web/<version>/js/home.js, so a phone keeps
    them for a year, and after an update the page asks for all of them anew: never an old script beside new texts."""
    return _version(tuple((s.st_mtime_ns, s.st_size) for s in (p.stat() for p in VERSIONED.values())))


@lru_cache(maxsize=2)
def _version(_changed: tuple[tuple[int, int], ...]) -> str:
    whole = hashlib.sha256()
    for name, path in sorted(VERSIONED.items()):
        whole.update(name.encode() + hashlib.sha256(path.read_bytes()).digest())
    return whole.hexdigest()[:10]


def shell(name: str) -> str:
    """The shell with one page in it. {{names}} are filled in from the same words the scripts use."""
    return _shell(name, version(), tuple(p.stat().st_mtime for p in (WEB / "shell.html", WEB / "pages" / f"{name}.html", *FILES)))


@lru_cache(maxsize=64)
def _shell(name: str, now: str, _changed: tuple[float, ...]) -> str:
    whole = (
        (WEB / "shell.html").read_text().replace("<!--main-->", (WEB / "pages" / f"{name}.html").read_text())
        .replace("<!--name-->", name)
    )
    whole = re.sub(r'(?<=")/web/(?=[\w/.-]+\.(?:js|css)")', f"/web/{now}/", whole)
    return re.sub(r"\{\{([\w.]+)\}\}", lambda m: html.escape(t(m[1])), whole)


def plain_head(name: str) -> Head:
    if f"search.{name}.title" in words() and name != "home":
        return Head(t(f"search.{name}.title"), t(f"search.{name}.about"), f"/{name}", searchable=name in SEARCHED)
    return Head(t(TITLES[name]), t("search.other.about"), "" if name in ("missing", "compare") else "/" if name == "home" else f"/{name}")


def level_head(level: int) -> Head:
    """A volunteer shows a friend the level they reached. Facebook reads the page at og:url again, so that one keeps the level."""
    picture = f"share/level-{level}.png"
    head = Head(t("search.level.title", level=level), t("search.level.about"), "/help", shared_as=f"/help?level={level}")
    return replace(head, picture=picture, picture_says=t("search.level.picture", level=level)) if picture in STATIC else head


def send(request: Request, body: bytes, media_type: str, cache: str = "no-cache") -> Response:
    font = media_type == "font/woff2"  # already compressed, and a changed font gets a new name
    if font:
        cache = FOREVER
    # What a browser never opens as a page needs no rules for pages: they are longer than some of our scripts.
    rules = {} if media_type in PARTS and not request.url.path.endswith("/sw.js") else SECURITY
    reply = Response(body, media_type=media_type, headers={**rules, "Cache-Control": cache})
    return small(request, reply, compress=not font and not media_type.startswith("image/png"))


def show(request: Request, name: str, head: Head | None = None, fills: Mapping[str, str] = NOTHING,
         cache: str = "no-cache", searchable: bool = True) -> Response:
    """`fills` holds what the server writes in place of a mark in the page. Marks without anything are taken out."""
    head = head or plain_head(name)
    text = menu.fill(shell(name), request, NOW.get(name, f"/{name}"))
    if fills:  # the page says what it has to say without scripts too
        text = re.sub(r"<noscript>.*?</noscript>\n?", "", text)
    for mark, written in {"<!--head-->": pages.head(head), **fills}.items():
        text = text.replace(mark, written, 1)
    reply = send(request, re.sub(r"<!--\w+-->", "", text).encode(), "text/html", cache)
    if searchable and head.searchable and settings.search_on:
        reply.headers["X-Robots-Tag"] = "max-image-preview:large"  # app/errors.py says noindex for all others
    return reply


@router.get("/help")
def help_check(request: Request, level: str = "") -> Response:
    reply = show(request, "help", level_head(int(level)) if re.fullmatch("[1-9][0-9]?", level) and int(level) <= LEVELS else None)
    if settings.turnstile_site_key:  # the only outside script on the site, and only on this page
        reply.headers["Content-Security-Policy"] = (
            POLICY.replace("script-src 'self'", f"script-src 'self' {BOT_CHECK}") + f"; frame-src {BOT_CHECK}")
    return reply


@router.get("/review")
def review(request: Request) -> Response:
    return show(request, "review")


@router.get("/admin")
def admin(request: Request) -> Response:
    return show(request, "admin")


@router.get("/faq")
def faq(request: Request) -> Response:
    return show(request, "faq")


@router.get("/corrections")
def corrections(request: Request) -> Response:
    return show(request, "corrections")


@router.get("/downloads")
def downloads(request: Request) -> Response:
    return show(request, "downloads")


@router.get("/leaderboard")
def leaderboard(request: Request) -> Response:
    return show(request, "leaderboard")


@router.get("/names")
def names(request: Request) -> Response:
    return show(request, "names")


@router.get("/web/{name:path}")
def static(request: Request, name: str) -> Response:
    asked = re.fullmatch(r"([0-9a-f]{10})/(.+)", name)
    path = VERSIONED.get(asked[2]) if asked else STATIC.get(name)
    if path is None:
        raise HTTPException(404)
    body, cache = path.read_bytes(), "no-cache"
    if asked and asked[1] == version():  # looked up after reading, so the two belong together
        cache = FOREVER
    elif asked and path.suffix != ".css":
        # From a page opened before an update. Its other scripts are old, so it must not get this new one.
        raise HTTPException(404)
    return send(request, body, TYPES[path.suffix], cache)


def also_head(pages: APIRouter) -> None:
    """Some programs that check links ask for the headers only."""
    for route in pages.routes:
        if isinstance(route, APIRoute) and route.methods and "GET" in route.methods:
            route.methods.add("HEAD")


class ForPeople(APIRoute):
    """Fits only a browser that opens an address. Programs keep the JSON reply for an unknown one."""

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        wants_page = b"text/html" in dict(scope.get("headers", [])).get(b"accept", b"")
        return super().matches(scope) if wants_page and scope.get("method") == "GET" else (Match.NONE, {})


def missing_page(request: Request) -> Response:
    reply = show(request, "missing")
    reply.status_code = 404
    return reply


router.routes.append(ForPeople("/{path:path}", missing_page, methods=["GET"], include_in_schema=False))
also_head(router)
