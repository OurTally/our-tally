"""The pages about the parties in a general election: all of them, and one."""
from html import escape

from fastapi import APIRouter, Request, Response

from app import addresses, menu, party_page
from app.db import Row
from app.pages import Head
from app.routes import performance
from app.routes.pages import elections, go, safely
from app.routes.reads import FRESH
from app.routes.web import also_head, missing_page, show
from app.words import t

router = APIRouter(include_in_schema=False)


@router.get("/{election:election}/parties")
@router.get("/{election:election}/parties/{slug}")
def parties(request: Request, election: str, slug: str = "") -> Response:
    """A by-election has one race, so its own page says it all."""
    held = next((e for e in elections() if e["slug"] == election), None)
    if election.startswith("by-") or not held:
        return go(addresses.area(election, addresses.OFFICES[0], [])) if election == menu.GENERAL else missing_page(request)
    return safely(request, "parties", lambda: show(request, "parties", *whole(held, slug), cache=FRESH))


def whole(election: Row, slug: str) -> tuple[Head, dict[str, str]]:
    """The head of the page, and what stands in place of its bare title."""
    bare = f"<h1>{escape(t('party.title'))}</h1>"
    name = election["name"]
    if not slug:
        head = Head(t("search.parties.title", election=name), t("search.parties.about", election=name), f"/{election['slug']}/parties",
                    searchable=True, steps=party_page.steps(election))
        return head, {bare: party_page.everyone(election, performance.parties(election["id"]))}
    found = performance.one_party(election["id"], slug)
    party = party_page.full_name(found["party"])
    head = Head(t("search.party.title", party=party, election=name), t("search.party.about", party=party, election=name), f"/{election['slug']}/parties/{slug}",
                searchable=True, steps=party_page.steps(election, found["party"]))
    return head, {bare: party_page.one(election, found)}


also_head(router)
