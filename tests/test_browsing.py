"""Lists of areas, stations and places, and results that are kept for a while."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import csv
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from public_site import (
    A1,
    A2,
    A3,
    CANDIDATES,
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

from app import settle, snapshots
from app.db import audit, tx
from app.main import app
from app.routes import public
from app.totals import totals


def test_browsing_and_paging(site: Site) -> None:
    web = site.web
    county = web.get(f"/elections/{site.id}/areas").json()["items"][0]
    assert county["name"] == "Tana"
    first = web.get("/stations", params={"election": site.id, "area": county["id"], "limit": 2}).json()
    rest = web.get("/stations", params={"election": site.id, "limit": 2, "cursor": first["next_cursor"]}).json()
    assert [s["code"] for s in first["items"] + rest["items"]] == [A1, A2, A3] and rest["next_cursor"] is None
    assert len(web.get("/stations", params={"election": site.id, "q": "example pri"}).json()["items"]) == 3
    assert web.get("/stations", params={"election": site.id, "q": "%"}).json()["items"] == []
    for path in ("/stations/999999999", "/forms/nope", "/forms/nope/history", "/elections/nope/seats", "/exports/nope.csv",
                 f"/results?election={site.id}&seat=99999999"):
        r = web.get(path)
        assert (r.status_code, r.json()["code"]) == (404, "not_found"), path
    assert web.get("/stations", params={"cursor": "x"}).status_code == 400
    assert web.get("/healthz").json() == {"ok": True}


def test_places_are_found_by_name(site: Site) -> None:
    ward = sql("SELECT id FROM areas WHERE election_id = %s AND kind = 'ward'", site.id)[0]["id"]
    assert site.change("wards", [{"code": "0095", "name": "Hirimani", "constituency_code": "019"}]).status_code == 200
    base = A1[:6]
    more = [station(base + "0094" + "801" + s, name="Hola Primary School") for s in ("02", "01")]
    more += [station(base + "0095" + "802" + "01", name="Old Hola Hall"), station(base + "0095" + "803" + "01", name="100% School")]
    assert site.change("polling-stations", more).status_code == 200
    v = site.version(site.upload(more[1]["code"]))

    def get(**params: Any) -> Any:
        r = site.web.get("/places", params={"election": site.id, **params})
        assert r.status_code == 200, r.text
        return r.json()

    def names(**params: Any) -> list[str]:
        return [p["name"] for p in get(**params)["items"]]

    both = get(q="hOLa")
    assert [p["name"] for p in both["items"]] == ["Hola Primary School", "Old Hola Hall"] and both["next_cursor"] is None
    hola = both["items"][0]
    assert "code" not in hola and "code" not in hola["stations"][0]
    assert (hola["ward"], hola["constituency"], hola["county"]) == ("Chewele", "Bura", "Tana")
    assert [(s["stream"], s["state"]) for s in hola["stations"]] == [(1, "waiting"), (2, "missing")]
    # A page never splits a centre, and the pages together are the whole list.
    first = get(q="hola", limit=1)
    assert first["items"] == [hola] and get(q="hola", limit=1, cursor=first["next_cursor"])["items"] == both["items"][1:]
    paged, cursor = [], ""
    while cursor is not None:
        part = get(limit=1, cursor=cursor)
        paged += part["items"]
        cursor = part["next_cursor"]
    assert paged == get()["items"] and sum(len(p["stations"]) for p in paged) == 7
    assert names(q="hirim") == ["100% School", "Old Hola Hall"] and names(q="%") == [] and names(q="100%") == ["100% School"]
    assert "Old Hola Hall" not in names(area=ward) and "Hola Primary School" in names(area=ward)
    # One station code finds its centre, with every stream.
    assert [len(p["stations"]) for p in get(q=more[0]["code"])["items"]] == [2] and names(q="zzz") == []
    assert site.web.get("/places", params={"election": "nope"}).status_code == 404
    assert site.web.get("/places", params={"election": site.id, "cursor": "x"}).status_code in (400, 422)
    assert site.web.get(f"/stations/{hola['stations'][0]['id']}").json()["streams"] == 2
    assert site.web.get(f"/forms/{form_of(v)}").json()["station"]["streams"] == 2


def test_the_country_is_added_up_once_at_a_time(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    v, times = site.settled(), []
    real = totals

    def slow(*args: Any) -> Any:
        times.append(1)
        time.sleep(0.2)
        return real(*args)

    monkeypatch.setattr(public, "KEEP", 30)
    monkeypatch.setattr("app.routes.public.totals", slow)
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: site.results(), range(8)))
    assert len(times) == 1 and all(r == replies[0] for r in replies)
    with tx() as c:
        settle.reprocess(c, v, "test")
    assert site.results() == replies[0]  # for a short while
    public._kept.clear()
    assert site.results()["tallied"] == 0


def test_what_is_quick_to_add_up_is_fresh_within_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(public, "KEEP", 30)
    monkeypatch.setattr(public, "_kept", {})
    for name, seconds, least, most in (("quick", 0, 1.5, 2.5), ("slow", 0.5, 4.5, 8)):
        public.keep(name, lambda s=seconds: {"slept": time.sleep(s)})  # type: ignore[misc, func-returns-value]
        assert least < public._kept[name][0] - time.monotonic() < most


def how_far(place: Any) -> list[int]:
    """`confirmed` is a part of `tallied`; the others add up to every form."""
    assert place["tallied"] + place["waiting"] + place["missing"] == place["forms_total"]
    return [place[k] for k in ("tallied", "confirmed", "waiting", "missing")]


def test_lists_show_how_far_each_station_is(site: Site) -> None:
    site.change("seats", [{"office": "mca", "area_kind": "ward", "area_code": "0094", "form_type": "36A"}])
    site.change("candidates", [{**CANDIDATES[0], "office": "mca", "area_code": "0094"}])
    done = site.settled(A1)
    waiting = site.version(site.upload(A2))
    get = site.web.get
    items = get("/stations", params={"election": site.id, "office": "president"}).json()["items"]
    assert [s["state"] for s in items] == ["tallied", "waiting", "missing"]
    with tx() as c:
        settle.open_task(c, done, "number", "rejected", "audit")
    assert site.results()["confirmed"] == 0
    people(done, "rejected", val(3))
    assert site.results()["confirmed"] == 0  # nobody checked the votes
    needed = sql("SELECT answers_needed AS n FROM tasks WHERE version_id = %s", done)[0]["n"]
    form = site.form(done)
    assert form["counts"]["rejected"]["people"] == needed >= 3 and form["votes"][0]["people"] is None
    with tx() as c:
        settle.open_task(c, done, "whole_form", "whole_form", "audit")
    decide(done, "whole_form", figures(45, 55, 100, 100, 500, 3, 0, 0))
    assert site.results()["confirmed"] == 1
    with tx() as c:
        settle.advance(c, waiting, 1, "preprocessed")
        settle.open_task(c, waiting, "number", "total", "doubt")
    items = get("/stations", params={"election": site.id}).json()["items"]
    assert how_far(items[1]) == [0, 0, 1, 1] and items[1]["forms_total"] == 2 and items[1]["turnout_forms"] is None
    assert items[0]["state"] == "missing"  # its other form
    parent, seen = None, []
    for _ in range(3):
        area = get(f"/elections/{site.id}/areas", params={"office": "president"} | ({"parent": parent} if parent else {})).json()["items"][0]
        assert area["stations"] == 3
        assert how_far(area) == [1, 1, 1, 1]
        parent = area["id"]
        seen.append(area["kind"])
    assert seen == ["county", "constituency", "ward"]
    assert get(f"/elections/{site.id}/areas", params={"parent": parent}).json()["items"] == []
    county = get(f"/elections/{site.id}/areas").json()["items"][0]  # both offices together
    assert how_far(county) == [1, 1, 1, 4] and county["forms_total"] == 6 and county["registered_voters"] is None


def test_seats_come_without_candidates(site: Site) -> None:
    site.change("seats", [{"office": "mca", "area_kind": "ward", "area_code": "0094", "form_type": "36A"}])
    site.change("candidates", [{**CANDIDATES[0], "office": "mca", "area_code": "0094"}])
    r = site.web.get(f"/elections/{site.id}/seats", params={"office": "president"}).json()
    assert r["offices"] == ["president", "mca"] and [s["office"] for s in r["items"]] == ["president"]
    assert "candidates" not in r["items"][0]
    seat = site.web.get(f"/elections/{site.id}/seats/{r['items'][0]['id']}").json()
    assert [k["name"] for k in seat["candidates"]] == ["Person 1", "Person 2"] and seat["office"] == "president"
    assert site.web.get(f"/elections/{site.id}/seats/99999999999999999999").status_code == 404


def test_results_say_when_they_last_changed(site: Site) -> None:
    def at() -> Any:
        return site.results()["updated_at"]

    assert at() is None
    v = site.settled()
    first = at()
    assert datetime.fromisoformat(first).utcoffset() == timedelta(0)
    with tx() as c:
        settle.open_task(c, v, "number", "rejected", "audit")
    assert at() == first  # nothing changed in public
    mark(site.web, v)
    second = at()
    assert second > first
    with tx() as c:
        settle.reject_version(c, v, "This is a form from another election.", "reviewer")
    assert at() > second  # also when votes are taken away
    county = site.web.get(f"/elections/{site.id}/areas").json()["items"][0]["id"]
    r = site.web.get("/results", params={"election": site.id, "seat": site.seat(), "area": county})
    assert r.json()["updated_at"] == at()


@pytest.mark.parametrize("seat", ["-1", "-99999999999999999999999", "99999999999999999999999", "9223372036854775807"])
def test_a_silly_seat_number_is_not_found(site: Site, seat: str) -> None:
    assert site.web.get(f"/elections/{site.id}/seats/{seat}").status_code == 404


def test_replies_for_everyone_may_be_kept_by_a_cdn(site: Site) -> None:
    v = site.settled()
    for path in ("/elections", f"/elections/{site.id}/areas", f"/elections/{site.id}/seats", f"/places?election={site.id}",
                 f"/elections/{site.id}/seats/{site.seat()}", "/stations", f"/results?election={site.id}&seat={site.seat()}",
                 f"/forms/{form_of(v)}", f"/forms/{form_of(v)}/history", "/audit", "/snapshots/latest", f"/exports/{site.id}.csv",
                 f"/elections/{site.id}/differences"):
        r = site.web.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=5", path
        assert "set-cookie" not in r.headers
    sent = TestClient(app).post("/reports", json={"version_id": v, "problem": "other"}, headers={"Origin": "http://testserver"})
    assert "set-cookie" in sent.headers and "public" not in sent.headers.get("cache-control", "")
    for path, status in (("/results?election=nope&seat=1", 404), ("/healthz", 200)):
        r = site.web.get(path)
        assert r.status_code == status and "public" not in r.headers.get("cache-control", ""), path
