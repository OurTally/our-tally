"""Setting up an election: places, seats, candidates, and changes that wait for an admin."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import json
import time

import pytest
from fastapi.testclient import TestClient
from public_site import (
    A1,
    A2,
    CANDIDATES,
    PRESIDENT,
    Site,
    account,
    ai,
    auth,
    current,
    form_of,
    fresh_answers,
    our_address,
    roomy_limits,
    site,
    sql,
    station,
    web,
)

from app.db import tx
from app.main import app
from app.routes.admin import need_admin
from app.routes.setup import apply_change


def test_setup_can_be_sent_again(site: Site) -> None:
    assert site.put("polling-stations", [station(A1), station(A2, 501)]).json() == {"added": 0, "changed": 1, "unchanged": 1}
    assert site.put("candidates", CANDIDATES).json() == {"added": 0, "changed": 0, "unchanged": 2}
    report = site.web.get(f"/elections/{site.id}/setup", headers=site.auth).json()
    assert report["loaded"]["polling_stations"] == 3
    assert {p["code"] for p in report["problems"]} == {"wrong_number_of_areas", "ballot_order_not_confirmed"}


def test_a_bad_row_refuses_the_whole_batch(site: Site) -> None:
    good, new = station(A1, 777), "004019009403201"
    wrong_place = {**station(new), "code": "005" + new[3:]}
    for bad, reason in ((station("004019009503201"), "unknown ward 0095"), (wrong_place, "county and constituency"),
                        ({**station(new), "stream": 2}, "does not agree"), (good, "same as row 0"),
                        ({**station(new), "registered_voters": -1}, "registered_voters")):
        r = site.put("polling-stations", [good, bad])
        assert r.status_code == 422 and r.json()["code"] == "bad_rows"
        assert r.json()["rows"][0]["row"] == 1 and reason in r.json()["rows"][0]["reason"]
    assert sql("SELECT registered_voters AS n FROM stations WHERE election_id = %s AND code = %s", site.id, A1) == [{"n": 500}]
    assert "area_kind" in site.put("seats", [{**PRESIDENT, "area_kind": "ward", "area_code": "0094"}]).text
    assert "no mp seat" in site.put("candidates", [{**CANDIDATES[0], "office": "mp", "area_code": "019"}]).text


def test_places_with_stations_cannot_move(site: Site) -> None:
    site.put("constituencies", [{"code": "020", "name": "Other", "county_code": "004"}])
    r = site.put("wards", [{"code": "0094", "name": "Chewele", "constituency_code": "020"}])
    assert r.status_code == 422 and "cannot move" in r.text


def test_candidates_are_fixed_once_a_form_is_read(site: Site) -> None:
    site.settled()
    site.status("draft")  # else every change waits for an admin
    r = site.put("candidates", [{**CANDIDATES[0], "name": "Someone else"}, CANDIDATES[1]])
    assert r.status_code == 422 and r.json()["rows"] == [
        {"row": 0, "reason": "candidates are fixed once forms have arrived; only the party can change"}]
    assert site.put("candidates", [{**CANDIDATES[0], "ballot_order": 3}]).status_code == 422
    assert site.put("candidates", [{**CANDIDATES[0], "party": "New"}, CANDIDATES[1]]).json()["changed"] == 1
    assert "fixed" in site.put("seats", [{**PRESIDENT, "form_type": "35A"}]).text


def test_an_open_election_waits_for_an_admin(site: Site) -> None:
    site.status("open")
    change = [station(A1, 9999)]
    first, again = site.put("polling-stations", change), site.put("polling-stations", change)
    assert first.status_code == 202 and first.json() == again.json()
    find = "SELECT registered_voters AS n FROM stations WHERE election_id = %s AND code = %s"
    assert sql(find, site.id, A1) == [{"n": 500}]
    with tx() as c:
        assert apply_change(c, site.id, "polling-stations", change)["changed"] == 1
    assert sql(find, site.id, A1) == [{"n": 9999}]
    log = sql("SELECT detail FROM audit_log WHERE action = 'setup_saved' ORDER BY seq DESC LIMIT 1")[0]["detail"]
    assert log["rows"][0]["before"]["registered_voters"] == 500
    site.status("closed")
    assert site.put("polling-stations", change).json()["code"] == "election_closed"


def test_a_full_batch_is_fast(web: TestClient, auth: dict[str, str]) -> None:
    site = Site(web, auth).places()
    rows = [station(f"0040190094{n // 50:03}{n % 50 + 1:02}") for n in range(5000)]
    began = time.monotonic()
    assert site.put("polling-stations", rows).json()["added"] == 5000
    assert time.monotonic() - began < 5
    assert site.put("polling-stations", rows + [station(A1)]).json()["code"] == "bad_batch"


def test_unchanged_setup_never_waits_for_an_admin(site: Site) -> None:
    site.version(site.upload())
    site.status("open")
    for kind, rows in (("", {"name": "Test", "held_on": "2027-08-10"}), ("wards", [{"code": "0094", "name": "Chewele", "constituency_code": "019"}]),
                       ("polling-stations", [station(A1), station(A2)]), ("seats", [PRESIDENT]), ("candidates", CANDIDATES)):
        r = site.put(kind, rows)
        assert r.status_code == 200 and r.json()["added"] == r.json()["changed"] == 0, kind
    assert sql("SELECT 1 FROM setup_changes WHERE election_id = %s", site.id) == []
    assert site.put("polling-stations", [station(A1, 501)]).status_code == 202
    assert sql("SELECT registered_voters AS n FROM stations WHERE election_id = %s AND code = %s", site.id, A1) == [{"n": 500}]


def test_a_waiting_file_is_linked_when_an_admin_approves_its_station(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    code = "004019009403201"
    v = site.version(site.upload(code))
    site.status("open")
    r = site.put("polling-stations", [station(code)])
    assert r.status_code == 202 and form_of(v) == "None"
    monkeypatch.setitem(app.dependency_overrides, need_admin, lambda: {"id": "stf_test", "role": "admin"})
    done = site.web.post(f"/admin/approvals/{r.json()['change_id']}", headers={"Origin": "http://testserver"},
                         json={"approve": True, "reason": "It is in the official register."})
    assert done.status_code == 200 and done.json()["result"]["added"] == 1, done.text
    assert current(v) and site.form(v)["station"]["code"] == code
