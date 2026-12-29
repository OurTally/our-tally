"""Made-up leaders for the pretend API: one race for the president, two for members of parliament."""
from fastapi import APIRouter

from app.parties import party
from tests.ui.fake_data import AREAS, Row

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
