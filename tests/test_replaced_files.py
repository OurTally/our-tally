"""Files that are replaced, wait for their station, or belong to two."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import json
import uuid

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
    mark,
    our_address,
    photo,
    roomy_limits,
    sql,
    station,
    web,
)
from public_site import open_site as site

from app import settle
from app.auth import cookie_sha
from app.db import tx


def test_a_replacement_cancels_work_and_stops_counting(site: Site) -> None:
    old = site.settled()
    assert site.results()["tallied"] == 1
    mark(site.web, old)
    task = sql("SELECT id FROM tasks WHERE version_id = %s", old)[0]["id"]
    helper = sql("INSERT INTO helpers (cookie_sha) VALUES (%s) RETURNING id", uuid.uuid4().hex)[0]["id"]
    sql("INSERT INTO claims (task_id, helper_id, expires_at) VALUES (%s, %s, now() + interval '3 minutes')", task, helper)
    new = site.version(site.upload(minutes=5))
    assert current(new) and not current(old)
    assert sql("SELECT state FROM tasks WHERE id = %s", task) == [{"state": "cancelled"}]
    assert sql("SELECT state FROM claims WHERE task_id = %s", task) == [{"state": "not_needed"}]
    r = site.results()
    assert r["tallied"] == 0 and r["waiting"] == 1
    assert r["candidates"][0]["ai_agreed"] is None  # not zero
    older = site.version(site.upload(minutes=3))
    assert current(new) and form_of(older) == form_of(new)
    kinds = [e["kind"] for e in site.web.get(f"/forms/{form_of(new)}/history").json()["items"]]
    assert kinds.count("file") == 3
    assert mark(site.web, old).json()["code"] == "form_replaced"


def test_going_back_to_an_earlier_file(site: Site) -> None:
    data = photo()
    first = site.version(site.upload(data=data))
    ai(first)
    second = site.version(site.upload(minutes=10))
    for minutes in (0, 5, 10):  # repeated, late, or no newer than what we have
        assert site.upload(data=data, minutes=minutes).status_code == 200
        assert current(second)
    assert site.upload(data=data, minutes=20).json()["duplicate"] is True
    assert current(first) and site.results()["candidates"][0]["ai_agreed"] == 45  # its settled votes stand
    assert len(sql("SELECT 1 FROM form_versions WHERE form_id = %s", form_of(first))) == 2


def test_going_back_reads_an_unsettled_file_again_but_never_a_rejected_one(site: Site) -> None:
    data = photo()
    first = site.version(site.upload(data=data))
    site.version(site.upload(minutes=10))
    site.upload(data=data, minutes=20)
    assert current(first) and sql("SELECT generation AS g FROM form_versions WHERE id = %s", first) == [{"g": 2}]
    with tx() as c:
        settle.reject_version(c, first, "wrong form", "reviewer")
    site.upload(data=data, minutes=30)
    assert not current(first)
    assert not current(site.version(site.upload(minutes=25)))  # an old file does not take a rejected one's place


def test_a_file_that_arrived_before_its_station(web: TestClient, auth: dict[str, str]) -> None:
    site, data = Site(web, auth).places(), photo()
    v, stays = site.version(site.upload(data=data)), site.version(site.upload("004019009409901"))
    site.put("polling-stations", [station(A1)])
    site.put("seats", [PRESIDENT])
    refused = site.upload(A1)
    assert (refused.status_code, refused.json()["code"]) == (409, "seat_without_candidates")
    problems = web.get(f"/elections/{site.id}/setup", headers=auth).json()["problems"]
    assert {"code": "ballot_order_not_confirmed",
            "what": "president 000: no candidates"} in problems
    assert form_of(v) == "None"  # linking now would lock the candidate list before it is loaded
    assert site.put("candidates", CANDIDATES).json()["added"] == 2
    assert current(v) and form_of(stays) == "None"
    assert sql("SELECT generation AS g FROM form_versions WHERE id = %s", v) == [{"g": 2}]  # read again with candidates


def test_sending_a_waiting_file_again_links_it(site: Site) -> None:
    data = photo()
    v = site.version(site.upload(data=data, election_id=None))
    assert form_of(v) == "None"
    site.upload(data=data)  # not newer
    assert form_of(v) == "None"
    site.upload(data=data, minutes=1)
    assert current(v)


def test_waiting_files_never_go_to_another_election(web: TestClient, auth: dict[str, str]) -> None:
    v = (one := Site(web, auth).places()).version(one.upload())
    Site(web, auth).ready()
    assert form_of(v) == "None"


def test_one_file_at_two_stations_counts_once(site: Site) -> None:
    site.status("open")
    data = photo()
    v = site.version(site.upload(A1, data))
    ai(v)
    site.upload(A2, data)  # not newer: changes nothing
    assert site.form(v)["flags"] == []
    for minutes in (1, 2, 3):
        assert site.upload(A2, data, minutes).json()["duplicate"] is True
    form, r = site.form(v), site.results()
    assert form["station"]["code"] == A1 and "same_file_two_stations" in form["flags"]
    assert r["tallied"] == 1 and r["missing"] == 2
    assert sql("SELECT kind, reason FROM tasks WHERE version_id = %s", v) == [{"kind": "whole_form", "reason": "doubt"}]
    other = sql("SELECT id FROM stations WHERE election_id = %s AND code = %s", site.id, A2)[0]["id"]
    assert site.web.get(f"/stations/{other}").json()["forms"][0]["votes_status"] is None


def test_a_form_that_iebc_disregards_goes_to_a_reviewer(site: Site) -> None:
    site.status("open")
    sent = site.upload()
    v = site.version(sent)
    ai(v)
    path = f"/uploads/{sent.json()['upload_id']}/disregarded"
    assert site.web.post(path).status_code == 401
    for _ in range(2):
        r = site.web.post(path, headers=site.auth)
        assert r.status_code == 200 and r.json() == {"version_id": v, "with_reviewer": True}
    assert sql("SELECT kind, state FROM tasks WHERE version_id = %s", v) == [{"kind": "whole_form", "state": "reviewer"}]
    form = site.form(v)
    assert form["tallied"] is True and form["votes"][0]["value"] == 45 and "iebc_disregarded" in form["flags"]
    assert [m["outcome"] for m in form["marks"]] == ["with_reviewer"]
    new = site.version(site.upload(minutes=5))
    assert current(new) and "iebc_disregarded" not in site.form(new)["flags"]
    assert site.web.post("/uploads/none/disregarded", headers=site.auth).status_code == 404
