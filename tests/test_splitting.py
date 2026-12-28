"""A number AI read two ways, settled by the officer's total and the ward (B) form."""

import pytest
from derived_kit import Ward, row
from settle_kit import (
    corrections,
    n,
    one,
    people,
    read_by,
    report,
    result,
    reviewer,
    settle_ready,
    tally,
    tasks,
    value,
    version,
    votes,
)

from app import settle
from app.checks import Value
from app.db import tx

RIGHT, WRONG = votes(), votes(candidate_1=n(61))  # 60 + 40 = 100


def unsure(ward: Ward, *more: dict[str, Value]) -> str:
    """The first form: AI read 60 and 61 for candidate 1, and everything else alike."""
    v = ward.versions[0]
    with tx() as c:
        settle_ready(c, v, values=WRONG)
        read_by(c, v, 1, "a", RIGHT, picture="original")
        for i, values in enumerate([RIGHT, *more]):
            read_by(c, v, 1, "bcd"[i], values)
        settle.open_task(c, v, "number", "candidate_1", "doubt", generation=1)
        settle.settle_ai(c, v, 1, {f: x for f, x in RIGHT.items() if f != "candidate_1"})
    return v


@pytest.fixture
def ward() -> Ward:
    return Ward(settled=0)


def test_the_number_that_fits_both_is_taken_and_flagged(ward: Ward) -> None:
    v = unsure(ward)
    people(v, "candidate_1", n(61))
    for f in ("candidate_2", "total", "valid"):  # it does not add up, so people were asked about the others
        if f in tasks(v):
            people(v, f, RIGHT[f])
    assert value(v, "candidate_1") == 61
    ward.read(ward.rows())
    assert (value(v, "candidate_1"), tasks(v), corrections(v)) == (60, {}, [(61, 60, "ai")])
    assert "iebc_number_used" in version(v)["flags"] and "sums_differ" not in version(v)["flags"]
    assert version(v)["votes_status"] == "people_confirmed" and tally(ward) == 60
    assert ward.compared()[ward.codes[0]] == ("matches", [])


@pytest.mark.parametrize("ward_form_first", [False, True])
def test_volunteers_are_not_asked_at_all(ward: Ward, ward_form_first: bool) -> None:
    if ward_form_first:
        ward.read(ward.rows())
        v = unsure(ward)
    else:
        v = unsure(ward)
        assert set(tasks(v)) == {"candidate_1"}
        ward.read(ward.rows())
    assert (value(v, "candidate_1"), tasks(v), version(v)["votes_status"]) == (60, {}, "ai_agreed")
    assert version(v)["flags"] == ["iebc_number_used"]


def test_the_flag_goes_when_a_reviewer_decides(ward: Ward) -> None:
    v = unsure(ward)
    ward.read(ward.rows())
    reviewer(v, "candidate_1", n(60))
    assert version(v)["flags"] == []


def test_people_decide_when_the_evidence_is_not_enough(ward: Ward) -> None:
    v = unsure(ward, votes(candidate_1=n(66)))
    ward.read(ward.rows())
    assert set(tasks(v)) == {"candidate_1"} and result(v, "candidate_1") is None, "three numbers, not two"


def test_one_model_alone_is_not_enough(ward: Ward) -> None:
    v = ward.versions[0]
    with tx() as c:
        settle_ready(c, v, values=WRONG)
        read_by(c, v, 1, "a", RIGHT, picture="original")
        settle.open_task(c, v, "number", "candidate_1", "doubt", generation=1)
        settle.settle_ai(c, v, 1, {f: x for f, x in RIGHT.items() if f != "candidate_1"})
    ward.read(ward.rows())
    assert set(tasks(v)) == {"candidate_1"} and result(v, "candidate_1") is None


def test_the_ward_form_alone_never_decides(ward: Ward) -> None:
    v = unsure(ward)
    ward.read(ward.rows(row(200, 61, 40, 101, 3)))  # 61 was read too, but the officer's total says 100
    assert set(tasks(v)) >= {"candidate_1"} and result(v, "candidate_1") is None


def test_never_against_a_reviewer_or_an_open_report(ward: Ward) -> None:
    v = unsure(ward)
    reviewer(v, "candidate_1", n(61))
    ward.read(ward.rows())
    assert value(v, "candidate_1") == 61 and "iebc_number_used" not in version(v)["flags"]


def test_a_reported_number_stays_with_people(ward: Ward) -> None:
    v = unsure(ward)
    report(v, "candidate_1")
    ward.read(ward.rows())
    assert set(tasks(v)) == {"candidate_1"}


def test_never_against_five_volunteers(ward: Ward) -> None:
    v = unsure(ward)
    with tx() as c:
        x = one(c, "SELECT value->'close_or_disputed' AS x FROM settings WHERE key = 'answers_needed'")["x"]
        c.execute("UPDATE tasks SET answers_needed = %s, max_answers = 9 WHERE version_id = %s", (x, v))
    people(v, "candidate_1", n(61))
    ward.read(ward.rows())
    assert value(v, "candidate_1") == 61 and "iebc_number_used" not in version(v)["flags"]


def test_a_form_with_more_open_questions_can_still_be_compared(ward: Ward) -> None:
    v = unsure(ward)
    w = ward.versions[1]
    with tx() as c:
        settle_ready(c, w)
        for f in ("candidate_1", "valid"):
            settle.open_task(c, w, "number", f, "doubt", generation=1)
        settle.settle_ai(c, w, 1, {f: x for f, x in RIGHT.items() if f not in ("candidate_1", "valid")})
    ward.read(ward.rows())
    assert value(v, "candidate_1") == 60 and set(tasks(w)) == {"candidate_1", "valid"}
    assert ward.compared()[ward.codes[1]] == ("not_settled_yet", [])
