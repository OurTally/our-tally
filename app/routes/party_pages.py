"""The pages about the parties in a general election: all of them, and one."""
from fastapi import APIRouter, Request, Response

from app import addresses, menu
from app.db import Row
from app.pages import Head
from app.routes.pages import elections, go, safely
from app.routes.performance import one_party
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
    if not slug:
        return show(request, "parties", Head(t("search.parties.title", election=held["name"]), t("search.parties.about", election=held["name"]), f"/{election}/parties"))
    return safely(request, "parties", lambda: show(request, "parties", party_head(held, slug)))


def party_head(election: Row, slug: str) -> Head:
    p = one_party(election["id"], slug)["party"]
    name = t("party.independent") if not p["name"] else p["name"] if p["short"] in (None, p["name"]) else f"{p['name']} ({p['short']})"
    return Head(t("search.party.title", party=name, election=election["name"]), t("search.party.about", party=name, election=election["name"]),
                f"/{election['slug']}/parties/{slug}")


also_head(router)
