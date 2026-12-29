"""Made-up leaders for the pretend API: one race for the president, two for members of parliament.
And the same races party by party."""
from fastapi import APIRouter, Request, Response

from app import party_page
from app.parties import facts, party
from app.routes.web import show
from tests.ui.fake_data import AREAS, Row
from tests.ui.fake_state import problem

router = APIRouter()
LEVEL = {"country": 0, "county": 1, "constituency": 2, "ward": 3}
VOTED = {"president": 0, "mp": 2, "mca": 3}


@router.get("/elections/{election}/leaders")
def leaders(election: str, office: str, area: int = 1) -> Row:
    level = max(LEVEL[AREAS[area]["kind"]] + 1, VOTED.get(office, 1))
    leading = [("Achieng Rosemary Naliaka", "Orange Democratic Movement"), ("Barasa Peter", "Independent")]
    places = [{"id": a["id"], "code": a["code"], "name": a["name"], "seat_id": 1, "forms_total": 12, "tallied": 8, "tie": False,
               "address": f"/2027/{office}/{a['slug']}", "leader": {"name": name, "called": name.split()[0], "party": party(of), "votes": 900, "ahead_by": 120}}
              for a, (name, of) in zip([a for a in AREAS.values() if LEVEL[a["kind"]] == level], leading * 4, strict=False)]
    many = VOTED.get(office, 1) and len(places) > 1
    return {"places": places, "parties": [{**party(of), "candidates": 2, "led": 1, "tied": 0, "behind": n} for n, (_, of) in enumerate(leading, 1)] if many else []}


def counts(candidates: int, led: int, behind: int, votes: int | None) -> Row:
    return {"candidates": candidates, "led": led, "tied": 0, "behind": behind, "votes": votes}


# No votes yet in the one ward. The first county has every seat, the second only its part of the race for the president.
OFFICES = [{"office": o, "races": races, "voted": voted, "votes": votes} for o, races, voted, votes in (("president", 1, 1, 4000), ("mp", 2, 2, 2000), ("mca", 1, 0, 0))]
PARTIES: list[Row] = [
    {**party("Orange Democratic Movement"), "seats": {"president": counts(1, 1, 0, 3000), "mp": counts(2, 1, 1, 1100), "mca": counts(1, 0, 0, None)}},
    {**party("Independent"), "seats": {"president": counts(1, 0, 1, 1000), "mp": counts(2, 1, 1, 900)}}]


@router.get("/elections/{election}/parties")
def parties(election: str) -> Row:
    return {"offices": OFFICES, "parties": PARTIES}


@router.get("/elections/{election}/parties/{slug}")
def one_party(election: str, slug: str) -> Row:
    found = next((p for p in PARTIES if p["slug"] == slug), None)
    if not found:
        raise problem(404, "not_found", "No such party.")
    return {"party": found, "facts": facts(slug), "offices": OFFICES, "counties": [
        {"code": a["code"], "name": a["name"], "slug": a["slug"], "region": region, "races": races, "seats": {o: n for o, n in found["seats"].items() if o in races}}
        for a, region, races in ((AREAS[2], "Coast", {"president": 1, "mp": 2, "mca": 1}), (AREAS[3], "Eastern", {"president": 1}))]}


@router.get("/{year:int}/parties")
@router.get("/{year:int}/parties/{slug}")
def parties_page(request: Request, year: int, slug: str = "") -> Response:
    election: Row = {"id": "e", "slug": str(year), "name": "Example general election 2027"}
    body = party_page.one(election, one_party("e", slug)) if slug else party_page.everyone(election, parties("e"))
    return show(request, "parties", fills={"<h1>Parties</h1>": body})
