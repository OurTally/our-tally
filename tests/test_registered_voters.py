"""The registered voters on the paper: shown when read, never waited for. Turnout uses the register."""
import pytest
from settle_kit import Place, agreed, ask, n, people, place, report, result, settle_ai, tally, tasks, v, version, votes
from worker_kit import GOOD, ONE, STRONG, TWO, Models, both_steps, models, state
from worker_kit import Place as OpenPlace

from app import settle
from app.db import tx

__all__ = ["agreed", "models", "place", "v"]
WITHOUT = {f: x for f, x in votes().items() if f != "registered"}


@pytest.mark.parametrize("asked", [False, True])
def test_a_form_counts_without_them(place: Place, v: str, asked: bool) -> None:
    if asked:  # as questions did that were open when the rule changed
        ask(v, "registered", "doubt")
    with tx() as c:
        settle_ai(c, v, 1, WITHOUT)
    assert (version(v)["votes_status"], tally(place), tasks(v)) == ("ai_agreed", 60, {})
    assert result(v, "registered") is None


def test_every_other_number_is_still_needed(place: Place, v: str) -> None:
    for f in WITHOUT:
        with pytest.raises(ValueError), tx() as c:
            settle_ai(c, v, 1, {k: x for k, x in WITHOUT.items() if k != f})


def test_a_report_about_them_is_still_answered(place: Place, agreed: str) -> None:
    report(agreed, "registered")
    assert (version(agreed)["votes_status"], set(tasks(agreed)), tally(place)) == ("under_review", {"registered"}, 60)
    people(agreed, "registered", n(50))
    assert version(agreed)["flags"] == ["differs_from_register"]


def test_iebcs_own_form_with_another_figure_asks_nobody(place: Place, v: str) -> None:
    with tx() as c:
        settle_ai(c, v, 1, WITHOUT)
        settle.open_task(c, v, "number", "registered", "derived_mismatch", n(250))
        settle.register_changed(c, place.stations[0])
    assert (version(v)["votes_status"], tasks(v), tally(place)) == ("ai_agreed", {}, 60)


def test_one_volunteer_is_no_proof_that_the_officer_wrote_another_figure(place: Place, v: str) -> None:
    ask(v, "registered", "doubt")
    people(v, "registered", n(0))
    with tx() as c:
        settle_ai(c, v, 1, WITHOUT)
    assert (version(v)["votes_status"], version(v)["flags"], result(v, "registered"), tally(place)) == ("ai_agreed", [], None, 60)


@pytest.mark.parametrize("other", ["2000", "?", "190"])
def test_the_first_pass_is_enough_when_only_they_are_unclear(models: Models, other: str) -> None:
    open_place = OpenPlace(["Ann One", "Bob Two"])
    for both in (True, False):
        spot = open_place if both else OpenPlace(["Ann One", "Bob Two"])
        version_id = spot.ready()
        models.asked.clear()
        models.answers = {ONE: [GOOD | {"registered": other}], TWO: [GOOD | ({"registered": other} if both else {})], STRONG: [GOOD]}
        both_steps(version_id)
        status, settled, asked = state(version_id)
        assert (status, asked, "registered" in settled, len(models.asked)) == ("ai_agreed", set(), False, 2)
