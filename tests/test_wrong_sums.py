"""An officer who added wrongly: every AI reading saw 60 and 40, and the officer wrote 101."""
import pytest
from derived_kit import Ward, row
from settle_kit import (
    answers,
    n,
    people,
    read_by,
    report,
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

WRONG_SUM = votes(total=n(101), valid=n(101))
DOUBTS = {"candidate_1", "candidate_2"}


def asked(ward: Ward, *others: dict[str, Value], prep: str = "{}") -> str:
    v = ward.versions[0]
    with tx() as c:
        c.execute("UPDATE form_versions SET prep = %s WHERE id = %s", (prep, v))
        settle_ready(c, v, values=WRONG_SUM)
        for i, values in enumerate([WRONG_SUM, *others]):
            read_by(c, v, 1, "abcd"[i % 4], values, picture="original")
        for f in DOUBTS:
            settle.open_task(c, v, "number", f, "doubt", generation=1)
        settle.settle_ai(c, v, 1, {f: x for f, x in WRONG_SUM.items() if f not in DOUBTS})
        settle.leave_to_reviewer(c, v)
    return v


@pytest.fixture
def ward() -> Ward:
    return Ward(settled=0)


@pytest.mark.parametrize("ward_form_first", [False, True])
def test_the_votes_are_tallied_when_iebc_has_the_same(ward: Ward, ward_form_first: bool) -> None:
    if ward_form_first:
        ward.read(ward.rows())
    v = asked(ward)
    if not ward_form_first:
        assert set(tasks(v, "reviewer")) == DOUBTS and not tasks(v), "no volunteer is asked"
        ward.read(ward.rows())
    assert (tasks(v), tasks(v, "reviewer"), version(v)["votes_status"], tally(ward)) == ({}, {}, "ai_agreed", 60)
    assert value(v, "total") == value(v, "valid") == 101, "as written"
    assert version(v)["flags"] == ["sums_differ", "iebc_votes_used"]
    assert ward.compared()[ward.codes[0]] == ("matches", [])


@pytest.mark.parametrize("printed", [row(200, 61, 40, 101, 3), row(200, 59, 41, 100, 3), row(200, 60, 40, 101, 3)])
def test_never_when_iebc_has_something_else(ward: Ward, printed: dict[str, Value]) -> None:
    v = asked(ward)
    ward.read(ward.rows(printed))
    assert set(tasks(v, "reviewer")) == DOUBTS and version(v)["votes_status"] == "needs_people"


def test_two_models_that_read_both_pictures_alike_are_enough(ward: Ward) -> None:
    v = asked(ward, WRONG_SUM, prep='{"ink_at_border": []}')
    with tx() as c:
        assert settle.settle_wrong_sum(c, v)
    assert (tasks(v, "reviewer"), version(v)["votes_status"], version(v)["flags"], tally(ward)) == ({}, "ai_agreed", ["sums_differ"], 60)
    assert value(v, "total") == 101
    ward.read(ward.rows())
    assert ward.compared()[ward.codes[0]] == ("matches", []) and version(v)["flags"] == ["sums_differ"]


def test_iebcs_form_still_opens_it_again(ward: Ward) -> None:
    v = asked(ward, WRONG_SUM)
    with tx() as c:
        assert settle.settle_wrong_sum(c, v)
    ward.read(ward.rows(row(200, 61, 40, 101, 3)))
    assert set(tasks(v)) >= {"candidate_1"} and version(v)["votes_status"] == "under_review"


@pytest.mark.parametrize("weak", [votes(candidate_2=n(0), total=n(61), valid=n(61)), None])
def test_fewer_views_or_a_digit_that_may_be_lost_are_not_enough(ward: Ward, weak: dict[str, Value] | None) -> None:
    v = ward.versions[0]
    with tx() as c:
        settle_ready(c, v, values=weak or WRONG_SUM)
        for model in "ab" if weak else "a":
            read_by(c, v, 1, model, weak or WRONG_SUM, picture="original")
        for f in DOUBTS:
            settle.open_task(c, v, "number", f, "doubt", generation=1)
        settle.settle_ai(c, v, 1, {f: x for f, x in (weak or WRONG_SUM).items() if f not in DOUBTS})
        assert not settle.settle_wrong_sum(c, v)
    assert set(tasks(v)) == DOUBTS


def test_one_other_reading_is_a_question_for_volunteers(ward: Ward) -> None:
    v = asked(ward, votes(candidate_1=n(61), total=n(101), valid=n(101)))
    assert set(tasks(v)) == DOUBTS
    ward.read(ward.rows())
    assert set(tasks(v)) == DOUBTS and value(v, "candidate_1") is None


def test_ink_in_a_box_read_as_empty_is_another_doubt(ward: Ward) -> None:
    v = asked(ward, prep='{"empty_boxes": ["candidate_2"]}')
    ward.read(ward.rows())
    assert set(tasks(v)) == DOUBTS and value(v, "candidate_2") is None


def test_more_votes_than_voters_is_another_doubt(ward: Ward) -> None:
    with tx() as c:
        c.execute("UPDATE stations SET registered_voters = 100 WHERE id = %s", (ward.stations[0],))
    v = ward.versions[0]
    with tx() as c:
        settle_ready(c, v, values=WRONG_SUM)
        for f in (*DOUBTS, "total", "valid", "registered"):
            settle.open_task(c, v, "number", f, "doubt", generation=1)
        settle.settle_ai(c, v, 1, {f: WRONG_SUM[f] for f in ("rejected", "objected", "disputed")})
        settle.leave_to_reviewer(c, v)
    ward.read(ward.rows())
    assert not tasks(v, "reviewer") and version(v)["votes_status"] == "needs_people" and tally(ward) == 0


def test_a_volunteer_who_saw_something_else_is_not_passed_over(ward: Ward) -> None:
    v = asked(ward)
    with tx() as c:
        c.execute("UPDATE tasks SET state = 'open' WHERE version_id = %s", (v,))
    people(v, "candidate_1", n(61))
    ward.read(ward.rows())
    assert value(v, "candidate_1") == 61 and "iebc_votes_used" not in version(v)["flags"]


@pytest.mark.parametrize(("typed", "tallied"), [(60, 60), (61, 0)])
def test_answers_that_do_not_count_yet_matter_only_when_they_differ(ward: Ward, typed: int, tallied: int) -> None:
    v = asked(ward)
    with tx() as c:
        answers(c, tasks(v, "reviewer")["candidate_1"]["id"], {"candidate_1": n(typed)}, 1, counts=False)
    ward.read(ward.rows())
    assert tally(ward) == tallied and ("iebc_votes_used" in version(v)["flags"]) == bool(tallied)


def test_a_marked_number_stays_with_people(ward: Ward) -> None:
    v = asked(ward)
    report(v, "candidate_1")
    ward.read(ward.rows())
    assert version(v)["votes_status"] == "needs_people"


def test_a_later_decision_ends_it(ward: Ward) -> None:
    v = asked(ward)
    ward.read(ward.rows())
    reviewer(v, "candidate_1", n(61))
    assert value(v, "candidate_1") == 61 and version(v)["flags"] == [] and tally(ward) == 61
