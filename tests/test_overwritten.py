"""A number written over another one. The form says 60 + 1 = 61, and the 1 stands on a 0."""
import pytest
from settle_kit import Place as Stations
from settle_kit import (
    n,
    people,
    read_by,
    reviewer,
    settle_ready,
    tally,
    tasks,
    value,
    version,
    votes,
)
from worker_kit import GOOD, ONE, STRONG, TWO, Models, Place, both_steps, models, place

from app import settle
from app.db import tx
from app.workers import second_pass

__all__ = ["models", "place"]

FORM = votes(candidate_1=n(60), candidate_2=n(1), total=n(61), valid=n(61))


@pytest.fixture
def form() -> tuple[Stations, str]:
    """AI read the second number as 0, 6 and 1. Volunteers are asked."""
    place = Stations()
    v = place.versions[0]
    with tx() as c:
        settle_ready(c, v, values=FORM | {"candidate_2": n(0)})
        read_by(c, v, 1, "a", FORM | {"candidate_2": n(6)}, picture="original")
        read_by(c, v, 1, "b", FORM, picture="original")
        settle.open_task(c, v, "number", "candidate_2", "doubt", generation=1)
        settle.settle_ai(c, v, 1, {f: x for f, x in FORM.items() if f != "candidate_2"})
    return place, v


def test_an_answer_that_breaks_the_sum_goes_to_a_reviewer(form: tuple[Stations, str]) -> None:
    place, v = form
    people(v, "candidate_2", n(0))
    assert (tally(place), version(v)["votes_status"], set(tasks(v)), set(tasks(v, "reviewer"))) == (0, "needs_people", set(), {"candidate_2"})
    reviewer(v, "candidate_2", n(1))
    assert (tally(place), value(v, "candidate_2"), version(v)["votes_status"], version(v)["flags"]) == (60, 1, "people_confirmed", [])


def test_a_reviewer_may_still_say_that_the_officer_added_wrongly(form: tuple[Stations, str]) -> None:
    place, v = form
    people(v, "candidate_2", n(0))
    reviewer(v, "candidate_2", n(0))
    assert value(v, "candidate_2") == 0 and tasks(v) and not tasks(v, "reviewer")
    while open_ := tasks(v):  # what AI read is asked about, as before: the other votes, then the totals
        people(v, next(iter(open_)), FORM[next(iter(open_))])
    assert (tally(place), version(v)["votes_status"], version(v)["flags"]) == (60, "people_confirmed", ["sums_differ"])


def test_an_answer_that_fits_the_sum_counts_at_once(form: tuple[Stations, str]) -> None:
    place, v = form
    people(v, "candidate_2", n(1))
    assert (tally(place), version(v)["votes_status"], tasks(v), tasks(v, "reviewer")) == (60, "people_confirmed", {}, {})


def test_a_wrong_answer_does_not_put_the_other_votes_in_doubt(place: Place, models: Models) -> None:
    """A volunteer typed 4 for 40 before the form was read again. AI is sure of the other number."""
    v = place.ready()
    with tx() as c:
        settle.open_task(c, v, "number", "candidate_2", "doubt")
        c.execute("UPDATE form_versions SET votes_status = 'preprocessed' WHERE id = %s", (v,))
    people(v, "candidate_2", n(4))
    models.answers = {ONE: [GOOD], TWO: [GOOD | {"candidate_2": "4"}], STRONG: [GOOD | {"candidate_2": "?"}]}
    both_steps(v)
    second_pass.step(v, 1)
    assert (version(v)["votes_status"], value(v, "candidate_1"), set(tasks(v)), set(tasks(v, "reviewer"))) == (
        "needs_people", 60, set(), {"candidate_2"})
