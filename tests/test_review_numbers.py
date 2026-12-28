"""Reviewers read a number like everyone else: no candidate's name, and no reason. Leaving a form out or moving it needs one."""
import pytest
from crowd_kit import ask, clean, form, one, result, sql, state
from staff_kit import Person, lost_file, only_open, station_beside

from app import tasks
from app.db import tx

__all__ = ["clean"]


def case(version: str, kind: str = "number", field: str = "candidate_1") -> tuple[str, Person]:
    task = ask(version, kind, field)
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", task)
    p = Person()
    assert p.web.post("/reviews/next").json() == {"id": task}
    return task, p


@pytest.mark.parametrize("more", [{}, {"reason": ""}])
def test_a_number_needs_no_reason(more: dict[str, str]) -> None:
    v = form()
    t, p = case(v)
    body = {"mark": "written", "as_written": "45", **more}
    assert p.web.post(f"/reviews/{t}/decision", json=body).json() == {"settled": True}
    saved = result(v)
    assert saved and saved["value"] == 45
    assert one("SELECT reason FROM review_cases WHERE task_id = %s", t) == "Read from the photo"


@pytest.mark.parametrize(("kind", "field"), [("number", "candidate_1"), ("whole_form", "whole_form")])
def test_leaving_a_form_out_needs_a_reason(kind: str, field: str) -> None:
    t, p = case(form(), kind, field)
    for more in ({}, {"reason": ""}, {"reason": "   short   "}):
        reply = p.web.post(f"/reviews/{t}/decision", json={"not_usable": True, **more})
        assert (reply.status_code, reply.json()["code"]) == (422, "reason_missing")
    assert state(t) == "reviewer"
    assert p.web.post(f"/reviews/{t}/decision", json={"not_usable": True, "reason": "The photo shows a table"}).json() == {"settled": True}


def test_moving_a_form_needs_a_reason() -> None:
    v = form()
    only_open(v)
    code = station_beside(v, 7)
    t, p = case(lost_file(), "station", "station")
    reply = p.web.post(f"/reviews/{t}/decision", json={"mark": "written", "as_written": code})
    assert (reply.status_code, reply.json()["code"]) == (422, "reason_missing")


@pytest.mark.parametrize(("field", "row"), [("candidate_1", "Row 1"), ("candidate_2", "Row 2"), ("rejected", "Rejected votes")])
def test_a_number_never_names_the_candidate(field: str, row: str) -> None:
    v = form()
    t, p = case(v, field=field)
    with tx() as c:
        names = tasks.candidate_names(c, v)
    reply = p.web.get(f"/reviews/{t}")
    assert reply.json()["row"] == row and reply.json()["fields"] == [{"field": field, "label": "Number"}]
    assert names and not [name for name in names.values() if name in reply.text]


def test_doubts_come_first_and_forms_with_the_fewest_left() -> None:
    many, few = form(), form()
    order = [ask(few, field="candidate_1")]
    behind = {ask(many, field=f) for f in ("candidate_1", "candidate_2", "total")}
    check = ask(form(), reason="audit")
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = ANY(%s)", [*order, *behind, check])
    p = Person()
    got = []
    for _ in range(5):
        got.append(p.web.post("/reviews/next").json()["id"])
        sql("UPDATE tasks SET state = 'cancelled' WHERE id = %s", got[-1])
    assert got[:1] == order and set(got[1:4]) == behind and got[4] == check
