"""How the numbers of a form are accepted and counted."""
import json
from typing import Any

import pytest
from settle_kit import (
    BLANK,
    GOOD,
    Place,
    agreed,
    ask,
    cells,
    corrections,
    log,
    n,
    one,
    people,
    place,
    report,
    result,
    reviewer,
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
from app.checks import Value
from app.db import tx

__all__ = ["GOOD", "Place", "agreed", "ask", "cells", "n", "one", "people", "place", "report", "reviewer", "settle_ai", "tally", "tasks", "v", "version", "votes", "whole_form"]


def test_ai_settles_a_whole_form_once(place: Place, agreed: str) -> None:
    assert version(agreed)["votes_status"] == "ai_agreed"
    assert tally(place) == 60
    with tx() as c:
        assert not settle_ai(c, agreed, 1, votes(candidate_1=n(50), candidate_2=n(50)))
    assert value(agreed, "candidate_1") == 60
    assert [r["action"] for r in log(agreed)] == ["form_received", "preprocessed", "settled"]


def test_ai_with_a_stale_generation_or_replaced_form_does_nothing(place: Place, v: str) -> None:
    with tx() as c:
        assert not settle_ai(c, v, 2, votes())
        place.publish(c, place.forms[0])
        assert not settle_ai(c, v, 1, votes())
    assert result(v, "total") is None


@pytest.mark.parametrize("bad", [
    votes(candidate_1=n(61)), votes(registered=n(5749)), votes(total=BLANK), votes(total=Value("", None, "unreadable")),
    {f: x for f, x in votes().items() if f != "rejected"}, votes(candidate_9=n(0)),
])  # fmt: skip
def test_ai_values_that_fail_a_check_are_refused(v: str, bad: dict[str, Value]) -> None:
    with pytest.raises(ValueError), tx() as c:
        settle_ai(c, v, 1, bad)
    assert result(v, "candidate_1") is None


def test_blank_total_settles_as_blank_and_is_flagged(place: Place, v: str) -> None:
    with tx() as c:
        c.execute("""UPDATE form_versions SET prep = '{"empty_boxes": ["total"]}' WHERE id = %s""", (v,))
        with pytest.raises(ValueError, match="total"):
            settle_ai(c, v, 1, votes())
        assert settle_ai(c, v, 1, votes(total=BLANK))
    row = result(v, "total")
    assert row and (row["value"], row["mark"]) == (None, "blank")
    assert version(v)["flags"] == ["total_left_blank"]
    assert tally(place) == 60


def test_details_never_move_the_votes(v: str) -> None:
    with tx() as c:
        assert settle_ai(c, v, 1, {"serial_number": Value("A 123", None, "written")})
        settle.open_task(c, v, "detail", "detail_stamp", "doubt")
    assert version(v)["votes_status"] == "preprocessed"
    assert tasks(v)["detail_stamp"]["priority"] == 6
    people(v, "detail_stamp", Value("yes", None, "written"))
    assert version(v)["details_status"] == "done"
    assert version(v)["votes_status"] == "preprocessed"


def test_a_form_only_moves_forward_and_only_for_the_current_generation(place: Place, v: str) -> None:
    def advance(generation: int, to: Any) -> bool:
        with tx() as c:
            return settle.advance(c, v, generation, to)

    assert not advance(2, "preprocessed")
    assert advance(1, "preprocessed") and not advance(1, "preprocessed")
    assert advance(1, "escalated") and not advance(1, "preprocessed")
    assert [r["action"] for r in log(v)] == ["form_received", "preprocessed", "escalated"]
    with tx() as c:
        assert settle_ai(c, v, 1, votes())
    assert not advance(1, "escalated")
    with tx() as c:
        settle.reprocess(c, v, "bad crop")
    assert not advance(1, "preprocessed") and advance(2, "escalated"), "a failed picture goes straight to escalated"
    with tx() as c:
        place.publish(c, place.forms[0])
        settle.reprocess(c, v, "replaced, so ignored")
    assert not advance(2, "escalated")


@pytest.mark.parametrize("status", ["needs_people", "under_review"])
def test_advance_never_takes_a_form_back_from_people(v: str, status: str) -> None:
    if status == "under_review":
        with tx() as c:
            settle_ai(c, v, 1, votes())
    ask(v, "total", "doubt" if status == "needs_people" else "report")
    with tx() as c:
        assert not settle.advance(c, v, 1, "escalated")
    assert version(v)["votes_status"] == status


def test_form_waits_until_every_open_field_is_settled_by_people(place: Place, v: str) -> None:
    ask(v, "candidate_1", "doubt")
    ask(v, "rejected", "doubt")
    with tx() as c:
        assert settle_ai(c, v, 1, {f: x for f, x in votes().items() if f not in ("candidate_1", "rejected")})
    people(v, "candidate_1", n(60))
    assert version(v)["votes_status"] == "needs_people"
    assert tally(place) == 0
    people(v, "rejected", n(0))
    assert version(v)["votes_status"] == "people_confirmed"
    assert tally(place) == 60
    row = result(v, "rejected")
    assert row and (row["value"], row["mark"], row["settled_by"], row["answers_needed"]) == (0, "written", "people", 3)
    assert row["task_id"]


def test_a_changed_number_is_counted_only_when_the_whole_set_is_ready(place: Place, agreed: str) -> None:
    ask(agreed, "candidate_1")
    people(agreed, "candidate_1", n(50))
    # 50 + 40 is not the total, so the numbers only AI read are now doubtful too. The old set is still counted.
    assert set(tasks(agreed)) == {"candidate_2"}
    assert (version(agreed)["votes_status"], version(agreed)["flags"]) == ("under_review", [])
    assert (tally(place), corrections(agreed)) == (60, [])
    assert "change" not in str(log(agreed)[-1]) and '"value": 50' not in json.dumps([r["detail"] for r in log(agreed)])
    people(agreed, "candidate_2", n(50))
    assert (version(agreed)["votes_status"], version(agreed)["flags"]) == ("people_confirmed", [])
    assert (value(agreed, "candidate_1"), value(agreed, "candidate_2"), tally(place)) == (50, 50, 50)
    assert sorted(corrections(agreed)) == [(40, 50, "people"), (60, 50, "people")]
    with tx() as c:
        assert not settle_ai(c, agreed, 1, votes())
    assert value(agreed, "candidate_1") == 50


def test_a_change_that_no_other_number_supports_needs_every_figure_checked(place: Place, agreed: str) -> None:
    ask(agreed, "candidate_1")
    people(agreed, "candidate_1", n(80))
    people(agreed, "candidate_2", n(40))
    assert (set(tasks(agreed)), tally(place)) == ({"total", "valid"}, 60)
    people(agreed, "total", n(100))
    assert tally(place) == 60
    people(agreed, "valid", n(100))
    assert (version(agreed)["votes_status"], version(agreed)["flags"], tally(place)) == ("people_confirmed", ["sums_differ"], 80)


def test_a_change_withdrawn_later_leaves_no_trace_in_the_tally(place: Place, agreed: str) -> None:
    ask(agreed, "candidate_1")
    people(agreed, "candidate_1", n(80))
    ask(agreed, "candidate_1", "audit")
    people(agreed, "candidate_1", n(60))
    people(agreed, "candidate_2", n(40))
    assert (version(agreed)["votes_status"], tally(place), corrections(agreed)) == ("people_confirmed", 60, [])


def test_one_valid_change_is_counted_at_once(place: Place, agreed: str) -> None:
    ask(agreed, "rejected")
    ask(agreed, "total")
    people(agreed, "rejected", n(5))
    assert (value(agreed, "rejected"), version(agreed)["votes_status"]) == (5, "under_review")
    people(agreed, "total", n(100))
    assert version(agreed)["votes_status"] == "people_confirmed"


def test_sums_that_differ_on_paper_become_a_flag_only_after_people_confirm(v: str) -> None:
    ask(v, "total", "doubt")
    with tx() as c:
        settle_ai(c, v, 1, {f: x for f, x in votes().items() if f != "total"})
    assert version(v)["flags"] == []
    people(v, "total", n(70))
    assert (version(v)["votes_status"], version(v)["flags"]) == ("people_confirmed", ["sums_differ"])


def test_answers_that_do_not_belong_to_the_task_are_refused(agreed: str) -> None:
    task = ask(agreed, "total")
    assert task
    for answer in ({"valid": n(1)}, {"total": n(1), "valid": n(1)}, {}, {"total": Value("1O", None, "written")}):
        with pytest.raises(ValueError), tx() as c:
            settle.settle_task(c, task, cells(answer), "people", "r")
