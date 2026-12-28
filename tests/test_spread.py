"""The votes of each candidate in the areas and polling stations inside an area. They must add up to the results."""
# ruff: noqa: F401, F811 - fixtures are imported by name
from typing import Any

from public_site import (
    A1,
    A2,
    Site,
    account,
    auth,
    decide,
    figures,
    form_of,
    fresh_answers,
    mark,
    our_address,
    roomy_limits,
    sql,
    web,
)
from public_site import open_site as site

from app.settle import Value


def get(site: Site, path: str, area: int | None) -> Any:
    r = site.web.get(path, params={"election": site.id, "seat": site.seat()} | ({"area": area} if area else {}))
    assert r.status_code == 200, r.text
    return r.json()


def adds_up(site: Site, area: int | None = None) -> list[Any]:
    """The rows give exactly what /results gives for the same area. Returns the rows."""
    reply = get(site, "/results/spread", area)
    whole, rows = get(site, "/results", area), reply["items"]
    assert reply["result"] == whole
    for c in whole["candidates"]:
        votes = [(r["votes"] or {}).get(c["candidate"]) or 0 for r in rows]
        assert sum(votes) == (c["ai_agreed"] or 0) + (c["people_confirmed"] or 0), c["candidate"]
    for k in ("forms_total", "tallied", "waiting", "missing"):
        assert sum(r[k] for r in rows) == whole[k], k
    return list(rows)


def ward(site: Site) -> int:
    return int(sql("SELECT id FROM areas WHERE election_id = %s AND kind = 'ward'", site.id)[0]["id"])


def test_the_rows_add_up_at_every_level(site: Site) -> None:
    site.settled(A1, (45, 55))
    site.settled(A2, (10, 20))
    names = []
    for area in (None, *(r["id"] for r in sql("SELECT id FROM areas WHERE election_id = %s", site.id))):
        names.append({r["name"] for r in adds_up(site, area)})
    assert {"Tana"} in names and {"Bura"} in names and {"Chewele"} in names
    reply = get(site, "/results/spread", ward(site))
    assert reply["inside"] == "stations" and len(reply["items"]) == 3
    assert sorted(r["votes"]["candidate_1"] for r in reply["items"] if r["votes"]) == [10, 45]
    late = next(r for r in reply["items"] if r["missing"])
    assert (late["votes"], late["form_id"], late["tallied"]) == (None, None, 0) and "code" not in late
    assert all(site.web.get(r["address"]).status_code == 200 for r in reply["items"])


def test_a_number_that_is_being_checked_is_not_given_away(site: Site) -> None:
    v = site.settled(A1, (45, 55))
    site.settled(A2, (10, 20))
    sql("UPDATE form_versions SET votes_status = 'needs_people' WHERE id = %s", v)
    row = next(r for r in adds_up(site, ward(site)) if r["form_id"] == form_of(v))
    assert (row["votes"], row["waiting"]) == (None, 1)


def test_an_empty_box_is_not_zero(site: Site) -> None:
    v = site.settled(A2, (10, 20))
    mark(site.web, v, problem="wrong_form", field=None)
    decide(v, "whole_form", figures(10, 0, 10, 10, 500, 3, 0, 0) | {"candidate_1": Value("", None, "blank")}, "reviewer")
    row = next(r for r in adds_up(site, ward(site)) if r["tallied"])
    assert row["votes"] == {"candidate_1": None, "candidate_2": 0}


def test_unknown_places_and_drafts(site: Site) -> None:
    seat = site.seat()
    for election, params in ((site.id, {"seat": 0}), (site.id, {"seat": seat, "area": 0}), ("t-none", {"seat": seat})):
        assert site.web.get("/results/spread", params={"election": election, **params}).status_code == 404
    site.status("draft")
    assert site.web.get("/results/spread", params={"election": site.id, "seat": seat}).status_code == 404
