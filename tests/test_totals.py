"""Adding up: what counts, blanks, the register and turnout so far."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import csv
import io
import json
from typing import Any

import pytest
from public_site import (
    A1,
    A2,
    A3,
    CANDIDATES,
    PRESIDENT,
    Site,
    account,
    auth,
    decide,
    figures,
    form_of,
    fresh_answers,
    mark,
    our_address,
    people,
    roomy_limits,
    sql,
    station,
    val,
    web,
)
from public_site import open_site as site

from app import settle
from app.db import audit, tx
from app.settle import Value


def test_partly_settled_forms_are_not_added_up(site: Site) -> None:
    v = site.version(site.upload())
    with tx() as c:
        settle.open_task(c, v, "number", "candidate_1", "doubt")
    people(v, "candidate_1", val(40))
    r = site.results()
    assert r["tallied"] == 0 and r["candidates"][0]["people_confirmed"] is None
    assert site.form(v)["votes"][0] == {"candidate": "candidate_1", "name": "Person 1", "party": "P1", "mark": "being_checked"}


def test_blank_is_never_zero_and_totals_are_split(site: Site) -> None:
    site.settled(A1, (45, 55))
    v = site.settled(A2, (10, 20))
    mark(site.web, v, problem="wrong_form", field=None)
    decide(v, "whole_form", figures(10, 0, 10, 10, 500, 3, 0, 0) | {"candidate_1": Value("", None, "blank")}, "reviewer")
    r, form = site.results(), site.form(v)
    one, two = r["candidates"]
    assert (one["ai_agreed"], one["people_confirmed"], one["stations_without_a_number"]) == (45, None, 1)
    assert (two["ai_agreed"], two["people_confirmed"], two["stations_without_a_number"]) == (55, 0, 0)
    assert turnout(r) == (0.206, 103, 500, 1, 3)  # the form with a blank is left out of both sides
    assert form["votes"][0]["value"] is None and form["votes"][0]["mark"] == "blank"
    assert form["votes"][1]["value"] == 0 and form["votes"][1]["as_written"] == "000"
    assert [r[k] for k in ("forms_total", "tallied", "confirmed", "waiting", "missing", "held")] == [3, 2, 1, 0, 1, 0]
    rows = {(x["station_code"], x["field"]): x for x in csv.DictReader(io.StringIO(site.web.get(f"/exports/{site.id}.csv").text))}
    assert rows[A2, "candidate_1"]["value"] == "" and rows[A2, "candidate_1"]["mark"] == "blank"
    assert rows[A2, "candidate_2"]["value"] == "0" and rows[A3, ""]["votes_status"] == "missing"


def test_turnout_uses_the_register(site: Site) -> None:
    v = site.settled()
    assert turnout(site.results()) == (0.206, 103, 500, 1, 3) and site.results()["registered_voters"] == 1500
    with tx() as c:
        settle.open_task(c, v, "number", "registered", "audit")
    people(v, "registered", val(200), "reviewer")  # AI read 500, so people alone cannot settle this
    assert "differs_from_register" in site.form(v)["flags"]
    assert turnout(site.results()) == (0.206, 103, 500, 1, 3)


def turnout(x: Any) -> tuple[Any, ...]:
    return tuple(x[k] for k in ("turnout", "voted", "turnout_registered_voters", "turnout_forms", "forms_total"))


def levels(site: Site, office: str = "president") -> dict[str, Any]:
    """The same figures wherever they are shown: the seat, each area, the centre and its streams."""
    params = {"election": site.id, "office": office}
    areas, parent = {}, None
    for kind in ("county", "constituency", "ward"):
        listed = site.web.get(f"/elections/{site.id}/areas", params={"office": office} | ({"parent": parent} if parent else {}))
        areas[kind] = listed.json()["items"][0]
        parent = areas[kind]["id"]
    places = site.web.get("/places", params=params).json()
    assert places["office"] == office
    return {"seat": site.results(), **areas, "places": places["items"],
            "streams": {s["id"]: s for p in places["items"] for s in p["stations"]},
            "stations": {s["id"]: s for s in site.web.get("/stations", params=params).json()["items"]}}


def test_turnout_so_far_uses_the_voters_of_the_same_forms(site: Site) -> None:
    empty = levels(site)
    for kind in ("seat", "county", "constituency", "ward"):
        assert turnout(empty[kind]) == (None, None, None, 0, 3) and empty[kind]["registered_voters"] == 1500
    v = site.settled()
    now = levels(site)
    for kind in ("seat", "county", "constituency", "ward"):
        assert turnout(now[kind]) == (0.206, 103, 500, 1, 3), kind  # never 103 of all 1500
        assert now[kind]["registered_voters"] == 1500
    assert [now["ward"][k] for k in ("tallied", "waiting", "missing")] == [1, 0, 2]
    one = sql("SELECT station_id FROM forms WHERE id = %s", form_of(v))[0]["station_id"]
    assert turnout(now["streams"][one]) == turnout(now["stations"][one]) == (0.206, 103, 500, 1, 1)
    assert (now["streams"][one]["form_id"], now["streams"][one]["tallied"]) == (form_of(v), 1)
    assert {s["form_id"] for i, s in now["streams"].items() if i != one} == {None}
    for p in now["places"]:
        assert p["forms_total"] == len(p["stations"]) and p["tallied"] == sum(s["tallied"] for s in p["stations"])
        assert p["voted"] == (103 if any(s["id"] == one for s in p["stations"]) else None)
    # Without an office, an area has no turnout, only its counts of forms.
    plain = site.web.get(f"/elections/{site.id}/areas").json()["items"][0]
    assert turnout(plain) == (None, None, None, None, 3) and (plain["tallied"], plain["missing"]) == (1, 2)


@pytest.mark.parametrize("hidden", ["candidate_2", "total", "rejected"])
def test_turnout_gives_away_no_hidden_number(site: Site, hidden: str) -> None:
    site.settled()
    before = levels(site)
    v = site.settled(A2, (171, 292))
    assert turnout(levels(site)["seat"]) == (0.569, 569, 1000, 2, 3)
    sql("UPDATE form_versions SET votes_status = 'needs_people' WHERE id = %s", v)
    sql("DELETE FROM field_results WHERE version_id = %s AND field = %s", v, hidden)
    after = levels(site)
    for kind in ("seat", "county", "constituency", "ward"):
        assert turnout(after[kind]) == turnout(before[kind]), kind
        assert after[kind]["registered_voters"] == 1500
    station_id = sql("SELECT station_id FROM forms WHERE id = %s", form_of(v))[0]["station_id"]
    for kind in ("streams", "stations"):
        x = after[kind][station_id]
        assert turnout(x) == (None, None, None, 0, 1) and (x["tallied"], x["waiting"], x["state"]) == (0, 1, "waiting")


def test_the_seat_of_an_area(site: Site) -> None:
    ward = sql("SELECT id FROM areas WHERE election_id = %s AND kind = 'ward'", site.id)[0]["id"]
    assert site.change("seats", [PRESIDENT, {"office": "mca", "area_kind": "ward", "area_code": "0094", "form_type": "39A"}]
                    ).status_code == 200
    site.change("candidates", [{**CANDIDATES[0], "office": "mca", "area_code": "0094"}])
    county = site.web.get(f"/elections/{site.id}/areas").json()["items"][0]["id"]

    def offices(**params: Any) -> list[str]:
        return [x["office"] for x in site.web.get(f"/elections/{site.id}/seats", params=params).json()["items"]]

    assert offices(area=ward, office="mca") == ["mca"] and offices(area=county) == ["president"]
    assert offices(area=county, office="mca") == [] and sorted(offices(area=ward)) == ["mca", "president"]
    # The state is that of one office, not of the form that is least far.
    v = site.settled()
    one = sql("SELECT station_id FROM forms WHERE id = %s", form_of(v))[0]["station_id"]
    assert levels(site)["streams"][one]["state"] == "tallied"
    assert levels(site, "mca")["streams"][one]["state"] == "missing"
    assert site.web.get("/places", params={"election": site.id}).json()["office"] == "president"


def test_a_lower_register_holds_the_votes_until_a_reviewer_approves(site: Site) -> None:
    v = site.settled()
    assert site.change("polling-stations", [station(A1, 100), station(A2, 400)]).json()["changed"] == 2
    r, form = site.results(), site.form(v)
    assert (r["tallied"], r["held"], r["candidates"][0]["ai_agreed"]) == (0, 1, None)
    assert "over_register" in form["flags"] and form["tallied"] is False
    decide(v, "whole_form", figures(45, 55, 100, 100, 500, 3, 0, 0), "reviewer")
    r = site.results()
    assert r["tallied"] == 1
    # Above 100% is shown as it is, with a flag.
    now = levels(site)
    for x in (r, now["county"], now["ward"], *(s for s in now["streams"].values() if s["tallied"])):
        assert turnout(x)[:4] == (1.03, 103, 100, 1) and x["over_register"] == 1
    site.change("polling-stations", [station(A1, 99)])  # that approval was for other figures
    assert site.results()["held"] == 1


def test_checked_means_every_vote(site: Site) -> None:
    v = site.settled()
    with tx() as c:
        settle.open_task(c, v, "number", "rejected", "audit")
    people(v, "rejected", val(3))
    r = site.results()
    assert [x["people_confirmed"] for x in r["candidates"]] == [None, None]
    assert (r["tallied"], r["confirmed"], r["waiting"]) == (1, 0, 0)
    area = site.web.get(f"/elections/{site.id}/areas", params={"office": "president"}).json()["items"][0]
    assert [area[k] for k in ("tallied", "confirmed", "waiting", "missing")] == [1, 0, 0, 2]
    with tx() as c:
        settle.open_task(c, v, "whole_form", "whole_form", "audit")
    decide(v, "whole_form", figures(45, 55, 100, 100, 500, 3, 0, 0))
    r = site.results()
    assert (r["tallied"], r["confirmed"]) == (1, 1)
