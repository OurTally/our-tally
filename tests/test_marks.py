"""Marks from the public that something is wrong, and what the form page says came of them."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import hashlib
import json
import uuid

import pytest
from public_replies import everything, reading
from public_site import (
    Site,
    account,
    auth,
    decide,
    figures,
    fresh_answers,
    mark,
    our_address,
    people,
    photo,
    roomy_limits,
    sql,
    station,
    val,
    web,
)
from public_site import open_site as site

from app import limits, settle
from app.auth import cookie_sha
from app.config import settings
from app.db import tx
from app.jobs import enqueue


def test_many_marks_make_one_task_and_change_no_total(site: Site) -> None:
    v = site.settled()
    before = site.results()["candidates"]
    for _ in range(6):
        assert mark(site.web, v, note="call me on 0700 000000").json() == {"received": True}
    for _ in range(2):
        mark(site.web, v, "same phone")
    assert sql("SELECT count(*) AS n FROM tasks WHERE version_id = %s", v) == [{"n": 1}]
    r = site.results()
    assert r["candidates"] == before and r["tallied"] == 1 and r["under_review"] == 1
    form = site.form(v)
    assert form["marks"] == [{"problem": "wrong_number", "field": "candidate_1", "count": 7, "outcome": "checking",
                              "reason": None, "decided_at": None}]
    assert form["votes"][0]["value"] == 45 and form["votes"][0]["under_review"] is True
    jobs = sql("SELECT 1 FROM procrastinate_jobs WHERE task_name = 'second_pass' AND args->>'version_id' = %s", v)
    assert len(jobs) == 1
    sql("UPDATE procrastinate_jobs SET status = 'succeeded' WHERE task_name = 'second_pass' AND args->>'version_id' = %s", v)
    sql("""UPDATE form_versions SET prep = prep || '{"looked_again": true}' WHERE id = %s""", v)  # as the worker does
    mark(site.web, v)
    assert len(sql("SELECT 1 FROM procrastinate_jobs WHERE task_name = 'second_pass' AND args->>'version_id' = %s", v)) == 1
    reading(v, "second_pass", candidate_1=556677)  # the AI's second look
    sql("""UPDATE tasks SET ai_recheck = '{"candidate_1": {"value": 556677}}' WHERE version_id = %s""", v)
    shown = everything(site, v)
    assert "0700 000000" not in shown and "556677" not in shown and "ai_recheck" not in shown


def test_each_kind_of_mark(site: Site) -> None:
    v = site.settled()
    for problem in ("wrong_station", "wrong_form", "bad_photo", "other"):
        assert mark(site.web, v, problem=problem, field=None).status_code == 200
    kinds = sql("SELECT kind, field, reason FROM tasks WHERE version_id = %s ORDER BY kind", v)
    assert kinds == [{"kind": k, "field": k, "reason": "report"} for k in ("station", "whole_form")]
    for bad in ("candidate_9", "station", None):
        assert mark(site.web, v, field=bad).json()["code"] == "unknown_field"
    assert mark(site.web, v, problem="spam").status_code == 422
    assert mark(site.web, v, note="x" * 501).status_code == 422


def test_outcomes_and_reopening_once(site: Site) -> None:
    v = site.settled()
    mark(site.web, v, field="rejected")
    people(v, "rejected", val(3))
    assert [m["outcome"] for m in site.form(v)["marks"]] == ["confirmed"]
    x = sql("SELECT value FROM settings WHERE key = 'answers_needed'")[0]["value"]["close_or_disputed"]
    for n in range(x):
        assert [m["outcome"] for m in site.form(v)["marks"]] == ["confirmed"], n
        mark(site.web, v, field="rejected")
    assert [m["outcome"] for m in site.form(v)["marks"]] == ["confirmed", "with_reviewer"]
    people(v, "rejected", val(4), "reviewer", "The photo shows 4.")
    marks = site.form(v)["marks"]
    assert [m["outcome"] for m in marks] == ["confirmed", "corrected"]
    assert marks[1]["reason"] == "The photo shows 4." and marks[1]["decided_at"]
    for _ in range(x + 1):
        mark(site.web, v, field="rejected")
    assert len(site.form(v)["marks"]) == 2  # reopened only once


def test_a_rejected_file_is_missing_but_still_shown(site: Site) -> None:
    v = site.settled()
    mark(site.web, v, problem="wrong_form", field=None)
    with tx() as c:
        settle.reject_version(c, v, "This is a form from another election.", "reviewer")
    r, form = site.results(), site.form(v)
    assert (r["tallied"], r["missing"]) == (0, 3) and r["candidates"][0]["ai_agreed"] is None
    assert form["tallied"] is False and form["votes_status"] == "not_usable"
    assert form["not_usable_reason"] == "This is a form from another election."
    assert form["marks"][0]["outcome"] == "not_usable" and form["marks"][0]["reason"] == form["not_usable_reason"]
    assert site.web.get(form["image"]["url"]).status_code == 200
    events = site.web.get(f"/forms/{form['id']}/history").json()["items"]
    assert events[-1]["kind"] == "not_usable" and events[-1]["reason"] == form["not_usable_reason"]
    place = site.web.get(f"/stations/{form['station']['id']}").json()["forms"][0]
    assert (place["id"], place["votes_status"], place["tallied"]) == (form["id"], "not_usable", False)


def test_marks_by_a_suspended_helper_look_like_any_other_but_open_nothing(site: Site) -> None:
    v, cookie = site.settled(), uuid.uuid4().hex
    sql("INSERT INTO helpers (cookie_sha, suspended) VALUES (%s, true)", cookie_sha(cookie))
    r = site.web.post("/reports", json={"version_id": v, "problem": "other"},
                      headers={"Cookie": f"helper={cookie}", "Origin": "http://testserver"})
    assert r.json() == {"received": True}
    theirs = {"problem": "other", "field": "whole_form", "count": 1, "outcome": "checking", "reason": None, "decided_at": None}
    assert site.form(v)["marks"] == [theirs]
    assert sql("SELECT 1 FROM tasks WHERE version_id = %s", v) == []
    assert sql("SELECT 1 FROM procrastinate_jobs WHERE task_name = 'second_pass' AND args->>'version_id' = %s", v) == []
    mark(site.web, v, problem="other", field=None)  # someone else marks the same
    assert site.form(v)["marks"] == [theirs | {"count": 2}]


def test_someone_who_reports_and_then_helps_is_one_reporter(site: Site) -> None:
    v, ours, helper = site.settled(), uuid.uuid4().hex, uuid.uuid4().hex
    sql("INSERT INTO helpers (cookie_sha) VALUES (%s)", cookie_sha(helper))
    for cookies in (f"reporter={ours}", f"reporter={ours}; helper={helper}"):
        site.web.post("/reports", json={"version_id": v, "problem": "wrong_number", "field": "candidate_1"},
                      headers={"Cookie": cookies, "Origin": "http://testserver"})
    assert sql("SELECT reporter_sha FROM reports WHERE version_id = %s", v) == [{"reporter_sha": cookie_sha(ours)}]
    assert cookie_sha(ours) != hashlib.sha256(ours.encode()).hexdigest() != limits.keyed(ours) != cookie_sha(ours)


@pytest.mark.parametrize("status", ["needs_people", "ai_agreed"])
def test_a_form_that_needed_the_second_queue_still_gets_its_look(site: Site, status: str) -> None:
    site.status("open")
    v = site.settled() if status == "ai_agreed" else site.version(site.upload())
    if status == "needs_people":
        with tx() as c:
            settle.open_task(c, v, "number", "candidate_2", "doubt")
    jobs = "SELECT status FROM procrastinate_jobs WHERE task_name = 'second_pass' AND args->>'version_id' = %s ORDER BY id"
    with tx() as c:
        enqueue(c, "second_pass", v, 1)
    sql("UPDATE procrastinate_jobs SET status = 'succeeded' WHERE task_name = 'second_pass' AND args->>'version_id' = %s", v)
    for _ in range(3):
        mark(site.web, v)
    assert [j["status"] for j in sql(jobs, v)] == ["succeeded", "todo"]


def test_made_up_cookies_on_one_network_reopen_nothing(site: Site) -> None:
    v = site.settled()
    mark(site.web, v)
    people(v, "candidate_1", val(45))
    for n in range(6):
        assert mark(site.web, v, f"made-up-{n}").status_code == 200
    assert [m["outcome"] for m in site.form(v)["marks"]] == ["confirmed"]


def test_a_correction_that_had_to_wait_is_not_called_confirmed(site: Site) -> None:
    """A decision that makes other numbers doubtful is saved after its own task has closed."""
    v = site.settled(votes=(46, 16))
    mark(site.web, v, field="candidate_1")
    people(v, "candidate_1", val(16), "reviewer")
    assert site.form(v)["marks"][0]["outcome"] == "checking"  # the sum no longer fits, so it waits
    right = figures(16, 46, 62, 62, 500, 3, 0, 0)
    while live := sql(f"SELECT field FROM tasks WHERE version_id = %s AND {settle.LIVE}", v):
        field = live[0]["field"]
        decide(v, field, right if field == "whole_form" else {field: right[field]}, "reviewer")
    form = site.form(v)
    assert form["votes"][0]["value"] == 16
    assert sql("""SELECT x.at > t.closed_at AS late FROM corrections x JOIN tasks t ON t.id = x.task_id
                  WHERE x.version_id = %s AND x.field = 'candidate_1'""", v) == [{"late": True}]
    assert form["marks"][0]["outcome"] == "corrected"
