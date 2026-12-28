"""What an admin must confirm before an election opens, and forms that arrive before that."""
# ruff: noqa: F401, F811 - fixtures are imported by name
from typing import Any

import pytest
from fastapi.testclient import TestClient
from public_site import (
    A1,
    A2,
    CANDIDATES,
    PRESIDENT,
    Site,
    account,
    auth,
    fresh_answers,
    mark,
    our_address,
    photo,
    roomy_limits,
    site,
    sql,
    station,
    web,
)

from app import health
from app.db import Row
from app.main import app
from app.routes.admin import need_admin

WHY = {"reason": "compared with a form"}
READ = """INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
          VALUES (%s, 1, 'first_pass', 'a', 'p', 'i', '{}')"""
SWAPPED = [{**CANDIDATES[0], "name": "Person 2"}, {**CANDIDATES[1], "name": "Person 1"}]


@pytest.fixture(autouse=True)
def as_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(app.dependency_overrides, need_admin, lambda: {"id": "stf_test", "role": "admin"})


def seat(site: Site) -> Row:
    return dict(site.web.get(f"/admin/elections/{site.id}/ballot-order").json()["seats"][0])


def confirm(site: Site, sha: str) -> Any:
    body = {"seat_id": seat(site)["seat_id"], "list_sha256": sha, **WHY}
    return site.web.post(f"/admin/elections/{site.id}/ballot-order", json=body)


def small(site: Site) -> None:
    areas = {"counties": 1, "constituencies": 1, "wards": 1}
    assert site.web.post(f"/admin/elections/{site.id}/expected-areas", json={"areas": areas, **WHY}).status_code == 200


def report(site: Site) -> Any:
    return site.web.get(f"/elections/{site.id}/setup", headers=site.auth).json()


def open_it(site: Site) -> Any:
    return site.web.post(f"/admin/elections/{site.id}/open", json=WHY)


def jobs(version: str) -> int:
    return len(sql("SELECT 1 FROM procrastinate_jobs WHERE status = 'todo' AND args->>'version_id' = %s", version))


def test_the_order_is_confirmed_for_exactly_this_list(site: Site) -> None:
    small(site)
    assert open_it(site).json()["code"] == "setup_has_errors"
    first = seat(site)
    assert site.put("candidates", SWAPPED).json()["changed"] == 2
    assert confirm(site, first["list_sha256"]).json()["code"] == "list_changed"  # not the list the admin looked at
    assert confirm(site, seat(site)["list_sha256"]).status_code == 200
    assert report(site)["seats_not_confirmed"] == [] == report(site)["problems"]
    site.put("candidates", CANDIDATES)
    site.put("candidates", SWAPPED)  # changed and changed back: look again
    assert [s["office"] for s in report(site)["seats_not_confirmed"]] == ["president"]
    assert open_it(site).json()["code"] == "setup_has_errors"
    assert confirm(site, seat(site)["list_sha256"]).status_code == 200
    assert open_it(site).json() == {"status": "open", "seats_open": 1, "seats_closed": 0}


def test_a_form_of_a_draft_waits_until_the_election_opens(site: Site) -> None:
    small(site)
    data = photo()
    v, twice = site.version(site.upload()), site.version(site.upload(A2, data))
    lost = site.version(site.upload("004019009409901"))
    site.upload("004019009403101", data, minutes=1)
    assert [jobs(x) for x in (v, twice, lost)] == [0, 0, 0]
    assert seat(site)["form_id"]  # an order can be checked against a real form
    assert site.put("candidates", SWAPPED).json()["changed"] == 2  # and corrected
    confirm(site, seat(site)["list_sha256"])
    assert open_it(site).status_code == 200
    assert [jobs(x) for x in (v, twice, lost)] == [1, 1, 1]
    assert sql("SELECT kind FROM tasks WHERE version_id = %s", twice) == [{"kind": "whole_form"}]
    v2 = site.version(site.upload(minutes=2))
    assert jobs(v2) == 1


def test_mistakes_in_the_setup_are_found(site: Site) -> None:
    site.put("candidates", [{**CANDIDATES[1], "ballot_order": 3, "name": " person  1"}])
    site.put("seats", [{**PRESIDENT, "form_type": "35A"}])
    codes = [p["code"] for p in report(site)["problems"]]
    assert {"same_person_twice", "wrong_form_type", "wrong_number_of_areas"} <= set(codes)
    r = site.put("polling-stations", [station(A1), station(A1), {**station(A2), "stream": 0}, {**station(A2), "code": "001019009403002"}])
    assert [b["row"] for b in r.json()["rows"]] == [1, 2, 3]


def test_an_older_change_does_not_undo_a_newer_one(site: Site) -> None:
    site.status("open")
    older = site.put("polling-stations", [station(A1, 600), station(A2, 600)]).json()["change_id"]
    newer = site.put("polling-stations", [station(A1, 700)]).json()["change_id"]
    shown = site.web.get(f"/admin/approvals/{older}").json()
    assert [(r["old"]["registered_voters"], r["new"]["registered_voters"]) for r in shown["rows"]] == [(500, 600), (500, 600)]
    yes = {"approve": True, "reason": "the register changed"}
    assert site.web.post(f"/admin/approvals/{newer}", json=yes).status_code == 200
    assert site.web.post(f"/admin/approvals/{older}", json=yes).json()["code"] == "newer_change_approved"
    assert sql("SELECT registered_voters AS n FROM stations WHERE election_id = %s AND code = %s", site.id, A1) == [{"n": 700}]


def test_an_account_switched_off_during_an_upload_saves_nothing(site: Site, account: tuple[str, str],
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    def opens(data: bytes, kind: str) -> bool:
        sql("UPDATE service_accounts SET active = false WHERE client_id = %s", account[0])
        return True

    monkeypatch.setattr("app.open_file.opens", opens)
    data = photo()
    try:
        assert site.upload(data=data).status_code == 401
    finally:
        sql("UPDATE service_accounts SET active = true WHERE client_id = %s", account[0])
    assert sql("SELECT 1 FROM form_versions v JOIN forms f ON f.id = v.form_id WHERE f.election_id = %s", site.id) == []


def test_a_candidate_too_many_is_removed_only_before_a_number_is_read(site: Site) -> None:
    small(site)
    site.put("candidates", [{**CANDIDATES[0], "ballot_order": 3, "name": "Not On Ballot"}])
    confirm(site, seat(site)["list_sha256"])
    v = site.version(site.upload())
    path = f"/admin/elections/{site.id}/remove-candidate"

    def remove(sha: str) -> Any:
        return site.web.post(path, json={"seat_id": seat(site)["seat_id"], "ballot_order": 3, "list_sha256": sha, **WHY})

    assert remove("0" * 64).json()["code"] == "list_changed"
    assert remove(seat(site)["list_sha256"]).json() == {"removed": True}
    assert [k["name"] for k in seat(site)["candidates"]] == ["Person 1", "Person 2"] and not seat(site)["confirmed"]
    log = sql("SELECT actor, detail->>'name' AS name FROM audit_log WHERE action = 'candidate_removed' AND detail->>'election_id' = %s", site.id)
    assert log == [{"actor": "admin", "name": "Not On Ballot"}]
    site.put("candidates", [{**CANDIDATES[0], "ballot_order": 3, "name": "Not On Ballot"}])
    site.status("open")
    sql(READ, v)
    assert remove(seat(site)["list_sha256"]).json()["code"] == "seat_is_open"


def test_nobody_reports_a_form_of_a_draft(site: Site) -> None:
    v = site.version(site.upload())
    assert mark(site.web, v).json()["code"] == "not_open_yet"
    assert sql("SELECT 1 FROM reports WHERE version_id = %s", v) == []
    site.status("open")
    assert mark(site.web, v).json() == {"received": True}


def test_waiting_forms_go_to_people_while_ai_is_down(site: Site) -> None:
    waiting, unread = site.version(site.upload()), site.version(site.upload(A2))
    sql("UPDATE form_versions SET votes_status = 'preprocessed' WHERE id = %s", waiting)
    path = f"/admin/elections/{site.id}/ask-people"
    assert site.web.post(path, json=WHY).json()["code"] == "not_open_yet"
    site.status("open")
    assert [site.web.post(path, json=WHY).json() for _ in range(2)] == [{"sent": 1}, {"sent": 0}]
    assert sql("SELECT kind, state::text FROM tasks WHERE version_id = %s", waiting) == [{"kind": "whole_form", "state": "open"}]
    assert sql("SELECT 1 FROM tasks WHERE version_id = %s", unread) == []


def test_a_form_that_waits_in_a_draft_is_not_stuck(site: Site) -> None:
    linked, lost = site.version(site.upload()), site.version(site.upload("004019009409901"))
    sql("UPDATE form_versions SET created_at = now() - interval '1 hour' WHERE id = ANY(%s)", [linked, lost])
    assert not {linked, lost} & set(health.status()["forms"]["stuck_versions"])
    site.status("open")
    assert {linked, lost} <= set(health.status()["forms"]["stuck_versions"])
