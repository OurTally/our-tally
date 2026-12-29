"""The pages about the parties in a general election: all of them, and one."""
from fastapi import APIRouter, Request, Response

from app import addresses, menu
from app.pages import Head
from app.routes.pages import elections, go
from app.routes.web import also_head, missing_page, show
from app.words import t

router = APIRouter(include_in_schema=False)


@router.get("/{election:election}/parties")
@router.get("/{election:election}/parties/{slug}")
def parties(request: Request, election: str, slug: str = "") -> Response:
    """A by-election has one race, so its own page says it all."""
    if election.startswith("by-") or not any(e["slug"] == election for e in elections()):
        return go(addresses.area(election, addresses.OFFICES[0], [])) if election == menu.GENERAL else missing_page(request)
    at = f"/{election}/parties" + (f"/{slug}" if slug else "")
    return show(request, "parties", Head(t("party.title"), t("search.other.about"), at))


also_head(router)
