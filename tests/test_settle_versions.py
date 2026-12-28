"""Replacing, rejecting and reading a form again."""
import uuid

import psycopg
import pytest
from settle_kit import (
    Place,
    again,
    agreed,
    answers,
    ask,
    cells,
    log,
    n,
    one,
    people,
    place,
    report,
    result,
    settle_ai,
    tally,
    tasks,
    v,
    value,
    version,
    votes,
    whole_form,
)

from app import settle
from app.db import tx

__all__ = ["again", "agreed", "place", "v"]


def with_claim(v: str, field: str) -> str:
    task = ask(v, field)
    with tx() as c:
        helper = one(c, "INSERT INTO helpers (cookie_sha) VALUES (%s) RETURNING id", uuid.uuid4().hex)["id"]
        return str(one(c, """INSERT INTO claims (task_id, helper_id, expires_at)
            VALUES (%s, %s, now() + interval '1 hour') RETURNING id""", task, helper)["id"])  # fmt: skip


def late(claim: str) -> None:
    """Enough people answer the task of this claim, but too late."""
    with tx() as c:
        task = one(c, "SELECT t.* FROM tasks t JOIN claims k ON k.task_id = t.id WHERE k.id = %s", claim)
        answers(c, task["id"], {task["field"]: n(1)}, 9)
        assert not settle.settle_task(c, task["id"], cells({task["field"]: n(1)}), "people", "r")


def claim_state(claim: str) -> str:
    with tx() as c:
        return str(one(c, "SELECT state FROM claims WHERE id = %s", claim)["state"])


def test_replacing_a_form_cancels_its_work_and_stops_counting_it(place: Place, agreed: str) -> None:
    claim = with_claim(agreed, "candidate_1")
    with tx() as c:
        new = place.publish(c, place.forms[0])
    assert tally(place) == 0
    assert (set(tasks(agreed, "cancelled")), claim_state(claim)) == ({"candidate_1"}, "not_needed")
    late(claim)
    assert value(agreed, "candidate_1") == 60
    assert ask(agreed, "total") is None
    with tx() as c:
        assert settle.is_current(c, new) and not settle.is_current(c, agreed)
        settle.make_current(c, place.forms[0], agreed)  # the earlier file is published again: its check was cut short
    assert (version(agreed)["votes_status"], version(agreed)["generation"]) == ("received", 2)


def test_rejecting_takes_the_votes_out_once_and_keeps_everything(place: Place, agreed: str) -> None:
    claim = with_claim(agreed, "candidate_1")
    for _ in range(2):
        with tx() as c:
            settle.reject_version(c, agreed, "a photo of another form", "reviewer")
    assert tally(place) == 0
    assert claim_state(claim) == "not_needed"
    assert value(agreed, "candidate_1") == 60, "kept as history"
    assert [r["action"] for r in log(agreed)].count("form_not_usable") == 1
    with tx() as c:
        settle.make_current(c, place.forms[0], agreed)
        assert not settle.is_current(c, agreed), "publishing the same file again does not undo the reviewer"
        new = place.publish(c, place.forms[0])
        assert settle.is_current(c, new)


def test_a_rejected_file_can_move_to_the_right_form() -> None:
    place = Place(stations=2)
    first, second = place.versions
    with tx() as c:
        settle_ai(c, first, 1, votes())
        with pytest.raises(ValueError, match="another form"):
            settle.make_current(c, place.forms[1], first)
        settle.reject_version(c, first, "it belongs to the other station", "reviewer")
        settle.make_current(c, place.forms[1], first)
        assert settle.is_current(c, first) and not settle.is_current(c, second)
    assert (version(first)["votes_status"], result(first, "total"), tally(place)) == ("received", None, 0)


def test_a_late_answer_after_reprocess_changes_nothing(place: Place, agreed: str) -> None:
    claim = with_claim(agreed, "candidate_1")
    with tx() as c:
        assert settle.reprocess(c, agreed, "bad crop") == 2
        job = one(c, "SELECT args FROM procrastinate_jobs WHERE args->>'version_id' = %s", agreed)
    assert job["args"] == {"version_id": agreed, "generation": 2}
    assert (claim_state(claim), tally(place)) == ("not_needed", 0)
    late(claim)
    assert result(agreed, "candidate_1") is None
    assert set(tasks(agreed)) == {"candidate_1"}, "the new task for the same field stays open"
    with tx() as c:
        assert not settle_ai(c, agreed, 1, votes()), "the old job is stale"
        assert settle_ai(c, agreed, 2, votes())
    late(claim)
    assert (tally(place), version(agreed)["votes_status"]) == (60, "under_review")


def test_a_mark_survives_reprocess_and_ai_cannot_answer_it(place: Place, agreed: str) -> None:
    first = report(agreed, "candidate_1")
    with tx() as c:
        settle.reprocess(c, agreed, "bad crop")
    again = tasks(agreed)["candidate_1"]
    assert (again["id"] != first, again["reason"], again["answers_needed"]) == (True, "report", 5)
    with tx() as c:
        assert one(c, "SELECT task_id FROM reports WHERE version_id = %s", agreed)["task_id"] == again["id"]
        assert settle_ai(c, agreed, 2, votes())
    assert (version(agreed)["votes_status"], set(tasks(agreed)), tally(place)) == ("under_review", {"candidate_1"}, 60)
    people(agreed, "candidate_1", n(60))
    assert version(agreed)["votes_status"] == "people_confirmed"


def test_people_may_answer_a_mark_before_ai_has_read_the_form(place: Place, agreed: str) -> None:
    report(agreed, "candidate_1")
    with tx() as c:
        settle.reprocess(c, agreed, "bad crop")
    people(agreed, "candidate_1", n(60))
    assert version(agreed)["votes_status"] == "received", "the workers still have to read the rest"
    with tx() as c:
        assert settle_ai(c, agreed, 2, votes())
    assert (version(agreed)["votes_status"], tally(place)) == ("people_confirmed", 60)


def test_a_mark_on_a_form_ai_is_still_reading_does_not_stop_it(v: str) -> None:
    ask(v, "whole_form", "report", "whole_form")
    assert version(v)["votes_status"] == "received"
    with tx() as c:
        assert settle_ai(c, v, 1, votes())
    assert version(v)["votes_status"] == "under_review"


def test_a_form_people_settled_completely_is_counted_again_after_reprocess(place: Place, agreed: str) -> None:
    ask(agreed, "whole_form", "audit", "whole_form")
    whole_form(agreed, votes())
    with tx() as c:
        settle.reprocess(c, agreed, "bad crop")
        assert settle_ai(c, agreed, 2, votes(candidate_1=n(50), candidate_2=n(50)))
    assert (version(agreed)["votes_status"], tally(place)) == ("people_confirmed", 60)


def test_reprocess_keeps_decisions_that_were_not_counted_yet(place: Place, agreed: str) -> None:
    ask(agreed, "candidate_1")
    people(agreed, "candidate_1", n(50))
    with tx() as c:
        settle.reprocess(c, agreed, "bad crop")
        assert settle_ai(c, agreed, 2, votes(candidate_1=n(50), candidate_2=n(50)))
    assert (value(agreed, "candidate_1"), tally(place), version(agreed)["votes_status"]) == (50, 50, "people_confirmed")


def test_reprocess_keeps_what_people_decided_and_asks_again_what_was_open(agreed: str) -> None:
    ask(agreed, "total", "doubt")
    people(agreed, "total", n(100))
    ask(agreed, "total", "report")
    with tx() as c:
        settle.reprocess(c, agreed, "bad crop")
        assert settle_ai(c, agreed, 2, votes())
    assert (version(agreed)["votes_status"], set(tasks(agreed))) == ("under_review", {"total"})
    people(agreed, "total", n(100))
    assert version(agreed)["votes_status"] == "people_confirmed"


def test_candidates_are_fixed_once_any_file_was_linked(place: Place, agreed: str) -> None:
    swap = "UPDATE candidates SET name = 'swapped' WHERE seat_id = %s AND ballot_order = 1"
    with tx() as c:
        new = place.publish(c, place.forms[0])
        settle.reject_version(c, new, "wrong form", "reviewer")
    with pytest.raises(psycopg.errors.CheckViolation), tx() as c:
        c.execute(swap, (place.seat,))


def test_a_file_declared_not_usable_by_a_suspended_reviewer_is_asked_again(place: Place, agreed: str) -> None:
    with tx() as c:
        settle.reject_version(c, agreed, "wrong form", "reviewer")
        assert settle.restore_version(c, agreed, "its reviewer was suspended")
        assert not settle.restore_version(c, agreed, "its reviewer was suspended")
        assert settle.is_current(c, agreed)
    assert (version(agreed)["votes_status"], set(tasks(agreed)), tally(place)) == ("needs_people", {"whole_form"}, 0)
    whole_form(agreed, votes())
    assert (version(agreed)["votes_status"], tally(place)) == ("people_confirmed", 60)


def test_a_newer_file_is_never_replaced_by_a_restored_one(place: Place, agreed: str) -> None:
    with tx() as c:
        settle.reject_version(c, agreed, "wrong form", "reviewer")
        new = place.publish(c, place.forms[0])
        assert not settle.restore_version(c, agreed, "r")
        assert settle.is_current(c, new)
