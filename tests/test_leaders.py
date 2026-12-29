"""Who leads in each race, and how many races each party leads. A race nobody can judge yet must never be given to anyone."""
# ruff: noqa: F401, F811 - fixtures are imported by name
from datetime import date
from typing import Any

import pytest
from public_site import A1, Site, account, auth, fresh_answers, our_address, roomy_limits, site, sql, web

from app.parties import FACTS, LISTED, _letters, _slug, facts, party
from app.routes.leaders import by_party, standing
from app.routes.performance import _region, _together

PLACE = {"id": 1, "code": "001", "name": "Changamwe", "seat_id": 1, "forms_total": 3, "tallied": 1}
UDA, ODM, NOBODY = "United Democratic Alliance", "Orange Democratic Movement", "Independent"


def race(*candidates: tuple[str, int | None]) -> Any:
    names = [{"candidate": f"candidate_{i}", "name": f"Person {i}", "party": p} for i, (p, _) in enumerate(candidates, 1)]
    return standing(PLACE, names, {f"candidate_{i}": n for i, (_, n) in enumerate(candidates, 1) if n is not None})


@pytest.mark.parametrize("votes", [(None, None), (0, 0), (40, None)])
def test_nobody_leads_before_the_votes_say_so(votes: tuple[int | None, int | None]) -> None:
    place, rows = race((UDA, votes[0]), (ODM, votes[1]))
    assert (place["leader"], place["tie"]) == (None, False)
    assert [(p["candidates"], p["led"], p["tied"], p["behind"]) for p in by_party([rows])] == [(1, 0, 0, 0)] * 2


def test_a_tie_has_no_leader() -> None:
    place, rows = race((UDA, 40), (ODM, 40), (NOBODY, 3))
    assert place["leader"] is None and place["tie"]
    assert [(p["short"], p["led"], p["tied"], p["behind"]) for p in by_party([rows])] == [("UDA", 0, 1, 0), ("ODM", 0, 1, 0), (None, 0, 0, 1)]


def test_races_are_added_up_by_party() -> None:
    races = [race((UDA, 5), (ODM, 9), (NOBODY, 1), (NOBODY, 2)), race((UDA, 7), ("orange democratic movement", 1)),
             race((NOBODY, 8), (UDA, 2)), race((UDA, 5), (ODM, None))]
    found = {p["short"]: (p["candidates"], p["led"], p["behind"]) for p in by_party([rows for _, rows in races])}
    assert found == {"UDA": (4, 1, 2), "ODM": (3, 1, 1), None: (3, 1, 2)}  # nobody can judge the last race yet
    assert races[0][0]["leader"]["ahead_by"] == 4 and races[0][0]["leader"]["party"]["code"] == "021"


def test_the_country_adds_up_every_county() -> None:
    """Also one where a single candidate has a number, and nobody can say who leads."""
    names = [{"candidate": f"candidate_{i}", "name": f"Person {i}", "party": p} for i, p in enumerate((UDA, ODM), 1)]
    whole, rows = _together([standing(PLACE, names, votes) for votes in ({"candidate_1": 5, "candidate_2": 9}, {"candidate_1": 7}, {})])
    assert {r["candidate"]: r["votes"] for r in rows} == {"candidate_1": 12, "candidate_2": 9}
    assert whole["leader"]["ahead_by"] == 3


def test_the_name_is_the_one_in_the_headline() -> None:
    names = [{"candidate": "candidate_1", "name": "Njeru Leo Muthende", "party": UDA}, {"candidate": "candidate_2", "name": "Njeru Ruben Muriithi", "party": ODM}]
    assert standing(PLACE, names, {"candidate_1": 9, "candidate_2": 1})[0]["leader"]["called"] == "Muthende"


def test_the_leaders_follow_the_tally(site: Site) -> None:
    v = site.settled(A1, (45, 55))
    county = sql("SELECT id FROM areas WHERE election_id = %s AND kind = 'county'", site.id)[0]["id"]

    def ask(**more: Any) -> Any:
        return site.web.get(f"/elections/{site.id}/leaders", params={"office": "president", **more})

    for more in ({}, {"area": county}):
        found = ask(**more).json()
        assert [(p["leader"]["name"], p["leader"]["votes"], p["tallied"], p["forms_total"]) for p in found["places"]] == [("Person 2", 55, 1, 3)]
        assert found["parties"] == []
    one = site.web.get(f"/elections/{site.id}/parties/p2").json()
    assert (one["party"]["name"], one["party"]["seats"]["president"]["led"], one["party"]["seats"]["president"]["votes"]) == ("P2", 1, 55)
    assert [(a["name"], a["region"], a["seats"]["president"]["votes"]) for a in one["counties"]] == [("Tana", "Coast", 55)]
    assert site.web.get(f"/elections/{site.id}/parties/nobody").status_code == 404
    sql("UPDATE form_versions SET votes_status = 'needs_people' WHERE id = %s", v)
    assert ask().json()["places"][0]["leader"] is None
    whole = site.web.get(f"/elections/{site.id}/parties").json()
    assert whole["offices"] == [{"office": "president", "races": 1, "voted": 0, "votes": 0}]
    assert ask(office="mp").json() == {"places": [], "parties": []}
    site.status("draft")
    assert ask().status_code == 404


def test_every_party_name_means_one_party() -> None:
    names = [_letters(n) for p in LISTED for n in (p["name"], *p["also"])]
    assert len(names) == len(set(names))
    assert party("A party nobody listed")["code"] is None and party("Independent")["key"] == "independent"


def test_an_old_election_keeps_the_symbols_of_its_time() -> None:
    name, then = "Party for Peace and Development", date(2022, 8, 9)
    assert (party(name, then)["symbol"], party(name, date(2027, 8, 10))["symbol"]) == ("086-2022.webp", "086.webp")
    assert (party("Muungano Party")["symbol"], party("The Mwananchi Party")["symbol"]) == ("050-2022.webp", "050.webp")
    rows = [{"candidate": f"candidate_{i}", "name": f"Person {i}", "party": p, "held_on": then} for i, p in enumerate((name, ODM), 1)]
    place, known = standing(PLACE, rows, {"candidate_1": 9, "candidate_2": 1})
    assert {place["leader"]["party"]["symbol"], by_party([known])[0]["symbol"]} == {"086-2022.webp"}


def test_every_party_has_its_own_address() -> None:
    codes: dict[str, set[str]] = {}
    for p in LISTED:
        codes.setdefault(_slug(p["short"]), set()).add(p["code"])
    assert all(len(found) == 1 for found in codes.values())
    # An address with the facts of another party would show them as its own.
    assert set(FACTS["parties"]) == {_slug(p["short"]) for p in LISTED} and len(FACTS["parties"]) == len(LISTED)
    assert facts("independent") is None and (facts("wdm") or {})["now"] == "Wiper Patriotic Front (WPF)"
    assert [_region(c) for c in ("006", "007", "036", "047", "048")] == ["Coast", "North Eastern", "Rift Valley", "Nairobi", None]
