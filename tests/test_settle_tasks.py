"""Checks by people, and reports that a number is wrong."""
import json
import uuid

import pytest
from settle_kit import (
    GOOD,
    Place,
    again,
    agreed,
    ask,
    log,
    n,
    people,
    place,
    report,
    result,
    reviewer,
    tally,
    tasks,
    v,
    value,
    version,
    votes,
    whole_form,
)

from app import sampling, settle
from app.checks import Value
from app.db import tx
from app.settling.asking import add_task

__all__ = ["again", "agreed", "place", "v"]


@pytest.fixture(autouse=True)
def three_answers() -> None:
    with tx() as c:
        c.execute("""UPDATE settings SET value = '{"normal": 3, "close_or_disputed": 5}' WHERE key = 'answers_needed'""")


def test_reports_alone_never_change_the_tally(place: Place, agreed: str) -> None:
    before = [result(agreed, f) for f in GOOD]
    for kind, field in (("number", "candidate_1"), ("station", "station"), ("whole_form", "whole_form")):
        first = ask(agreed, field, "report", kind)
        assert first and ask(agreed, field, "report", kind) == first
        assert version(agreed)["votes_status"] == "under_review"
        assert tally(place) == 60
    after = [result(agreed, f) for f in GOOD]
    assert all(r and r["under_review"] for r in after)
    assert [r and r["value"] for r in after] == [r and r["value"] for r in before]
    assert {t["priority"] for t in tasks(agreed).values()} == {2}
    assert {t["answers_needed"] for t in tasks(agreed).values()} == {5}


def test_station_report_confirmed_returns_to_the_old_status(place: Place, agreed: str) -> None:
    ask(agreed, "station", "report", "station")
    assert tasks(agreed) == {}, "volunteers do not know the codes"
    assert log(agreed)[-1]["detail"]["with_reviewer"]
    reviewer(agreed, "station", Value(place.codes[0], None, "written"))
    assert version(agreed)["votes_status"] == "ai_agreed"


def test_a_reviewer_naming_another_station_takes_the_file_away(place: Place, agreed: str) -> None:
    ask(agreed, "station", "report", "station")
    assert set(tasks(agreed, "reviewer")) == {"station"}
    assert (version(agreed)["votes_status"], tally(place)) == ("under_review", 60)
    reviewer(agreed, "station", Value("004019009400999", None, "written"))
    assert tally(place) == 0
    with tx() as c:
        assert not settle.is_current(c, agreed)


def test_a_check_is_no_reason_to_doubt_a_number(place: Place, agreed: str) -> None:
    """Checking a counted number changes nothing people see, until an answer differs or someone marks it as wrong."""
    ask(agreed, "candidate_1", "audit")
    row = result(agreed, "candidate_1")
    assert version(agreed)["votes_status"] == "ai_agreed" and row and not row["under_review"]
    assert "priority" not in log(agreed)[-1]["detail"], "the public log does not say what kind of check it is"
    ask(agreed, "rejected", "audit")
    ask(agreed, "rejected", "report")
    assert version(agreed)["votes_status"] == "under_review"
    people(agreed, "rejected", n(3))
    assert (version(agreed)["votes_status"], set(tasks(agreed))) == ("people_confirmed", {"candidate_1"})
    people(agreed, "candidate_1", n(50))
    assert (version(agreed)["votes_status"], tally(place)) == ("under_review", 60)


def test_whole_form_check_keeps_the_form_counted_and_opens_nothing_else(place: Place, agreed: str) -> None:
    ask(agreed, "whole_form", "report", "whole_form")
    ask(agreed, "candidate_1")
    people(agreed, "candidate_1", n(60))
    row = result(agreed, "candidate_1")
    assert row and row["under_review"], "the whole form is still being checked"
    whole_form(agreed, votes())
    assert (version(agreed)["votes_status"], tasks(agreed), tally(place)) == ("people_confirmed", {}, 60)


@pytest.mark.parametrize("reason", ["report", "doubt"])
def test_a_whole_form_check_is_not_bypassed_by_single_decisions(place: Place, agreed: str, reason: str) -> None:
    ask(agreed, "whole_form", reason, "whole_form")
    for f, x in votes().items():
        reviewer(agreed, f, x)
    assert (version(agreed)["votes_status"], set(tasks(agreed)), tally(place)) == ("under_review", {"whole_form"}, 60)
    whole_form(agreed, votes(candidate_1=n(1)))
    assert (version(agreed)["votes_status"], value(agreed, "candidate_1")) == ("people_confirmed", 60)


def test_a_whole_form_answer_replaces_the_set_in_one_step(place: Place, agreed: str) -> None:
    ask(agreed, "whole_form", "report", "whole_form")
    whole_form(agreed, votes(candidate_1=n(50), candidate_2=n(50)))
    assert (version(agreed)["votes_status"], tasks(agreed), tally(place)) == ("people_confirmed", {}, 50)


def test_a_report_cannot_ride_on_another_task(agreed: str) -> None:
    report(agreed, "rejected")
    people(agreed, "rejected", n(3))
    ask(agreed, "rejected", "audit")
    assert report(agreed, "rejected") is None
    assert tasks(agreed)["rejected"]["answers_needed"] == 3
    assert report(agreed, "rejected", 4), "now 5 different people have reported it again"
    assert set(tasks(agreed, "reviewer")) == {"rejected"}


def test_a_report_that_joined_a_doubt_counts_as_decided(agreed: str) -> None:
    doubt = ask(agreed, "rejected", "doubt")
    assert report(agreed, "rejected") == doubt
    people(agreed, "rejected", n(3))
    assert report(agreed, "rejected") is None


def test_a_decided_report_reopens_once_for_a_reviewer_after_many_new_reports(agreed: str) -> None:
    ask(agreed, "candidate_1")
    people(agreed, "candidate_1", n(60))
    assert ask(agreed, "candidate_1") is None

    def more_reports(network: str | None = None) -> None:
        with tx() as c:
            for _ in range(5):
                c.execute("""INSERT INTO reports (version_id, problem, field, reporter_sha, network_sha)
                    VALUES (%s, 'wrong_number', 'candidate_1', %s, %s)""", (agreed, uuid.uuid4().hex, network or uuid.uuid4().hex))  # fmt: skip

    more_reports("one network")
    assert ask(agreed, "candidate_1") is None, "one person with many cookies"
    more_reports()
    assert ask(agreed, "candidate_1")
    assert "candidate_1" in tasks(agreed, "reviewer")
    reviewer(agreed, "candidate_1", n(60))
    more_reports()
    assert ask(agreed, "candidate_1") is None


def test_a_task_never_gets_easier_or_less_urgent(v: str) -> None:
    ask(v, "total", "doubt")
    ask(v, "total", "report")
    ask(v, "total", "audit")
    task = tasks(v)["total"]
    assert (task["priority"], task["answers_needed"]) == (1, 5)
    ask(v, "total", "report")
    with tx() as c:
        add_task(c, v, "number", "total", "doubt", for_reviewer=True)
    steps = [(r["action"], r["detail"]["answers_needed"], r["detail"]["with_reviewer"]) for r in log(v)[1:]]
    assert steps == [("check_opened", 3, False), ("check_raised", 5, False), ("check_raised", 5, True)]


def test_the_log_never_says_why_a_check_was_opened(agreed: str) -> None:
    ask(agreed, "total", "derived_mismatch")
    entry = log(agreed)[-1]
    assert entry["action"] == "check_opened" and "derived" not in json.dumps(entry["detail"])


def test_a_stale_worker_cannot_open_a_task(agreed: str) -> None:
    with tx() as c:
        settle.reprocess(c, agreed, "r")
        assert settle.open_task(c, agreed, "whole_form", "whole_form", "doubt", generation=1) is None
        assert settle.open_task(c, agreed, "whole_form", "whole_form", "doubt", generation=2)


def test_forms_waiting_for_ai_can_be_sent_to_people() -> None:
    place = Place(stations=3)
    with tx() as c:
        for waiting in place.versions[:2]:
            settle.advance(c, waiting, 1, "preprocessed")
        assert [settle.send_to_people(c, place.election, "AI is down", 1) for _ in range(3)] == [1, 1, 0]
        assert not settle.settle_ai(c, place.versions[0], 1, votes()), "AI comes back too late"
    assert [set(tasks(v)) for v in place.versions] == [{"whole_form"}, {"whole_form"}, set()]
    whole_form(place.versions[0], votes())
    assert (version(place.versions[0])["votes_status"], tally(place)) == ("people_confirmed", 60)


@pytest.mark.parametrize(("field", "priority"), [("candidate_1", 1), ("total", 1), ("rejected", 1), ("objected", 2), ("disputed", 2)])
def test_votes_are_asked_before_numbers_that_change_no_result(v: str, field: str, priority: int) -> None:
    ask(v, field, "doubt")
    assert tasks(v)[field]["priority"] == priority
    assert priority < sampling.PRIORITY["random"], "a form is not counted while it waits, so before the random checks"


def test_a_check_that_ends_on_a_reviewers_number_is_in_the_log(agreed: str) -> None:
    """The number stays, but the form is no longer `under_review`, which is public."""
    ask(agreed, "candidate_1")
    with tx() as c:
        add_task(c, agreed, "whole_form", "whole_form", "report")
    whole_form(agreed, votes(), "reviewer")
    assert version(agreed)["votes_status"] == "under_review"
    before = len(log(agreed))
    people(agreed, "candidate_1", n(55))
    assert value(agreed, "candidate_1") == 60 and version(agreed)["votes_status"] == "people_confirmed"
    assert log(agreed)[before:]
