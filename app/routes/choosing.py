"""Choosing an election and a seat, from the menus at the top of every page."""
from html import escape

from fastapi import APIRouter, Request, Response

from app import addresses, menu
from app.pages import Head
from app.routes import pages
from app.routes.web import also_head, show
from app.words import t

router = APIRouter(include_in_schema=False)


@router.get("/choose")
def choose(request: Request) -> Response:
    """This seat in the chosen election, otherwise in the newest one that has it, otherwise in the next general election."""
    def make() -> Response:
        election, office = menu.chosen(request)
        office = office or addresses.OFFICES[0]
        every = sorted(pages.elections(), key=lambda e: e["slug"] != election)  # the chosen one first, the others stay newest first
        slug = next((e["slug"] for e in every if office in pages.offices(e["id"])), menu.GENERAL)
        return pages.go(addresses.area(slug, office, []))
    return pages.safely(request, "home", make)


@router.get("/by-elections")
def by_elections(request: Request) -> Response:
    def make() -> Response:
        rows = [f'<li><a href="{escape(addresses.area(e["slug"], seats[0], []))}"><b>{escape(e["name"].removesuffix(" by-election"))}</b> '
                f'<span>{escape(", ".join(t(f"office.{o}") for o in seats))}, {e["held_on"].day} {e["held_on"]:%B %Y}</span></a></li>'
                for e in pages.elections() if e["slug"].startswith("by-") and (seats := pages.offices(e["id"]))]
        body = f'<ul class="rows">{"".join(rows)}</ul>' if rows else f'<p>{escape(t("by_elections.none"))}</p>'
        head = Head(t("menu.by_elections"), t("search.other.about"), "/by-elections")
        return show(request, "by-elections", head, fills={"<!--list-->": body})
    return pages.safely(request, "missing", make)


also_head(router)
