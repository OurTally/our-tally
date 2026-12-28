"""Numbers above the register of voters, and a register that changes."""
from settle_kit import (
    Place,
    agreed,
    ask,
    n,
    people,
    place,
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
from app.db import tx

__all__ = ["agreed", "place", "v"]


def set_register(place: Place, voters: int) -> None:
    with tx() as c:
        c.execute("UPDATE stations SET registered_voters = %s WHERE id = %s", (voters, place.stations[0]))
        settle.register_changed(c, place.stations[0])


def test_people_cannot_push_a_counted_form_over_the_register(place: Place, agreed: str) -> None:
    ask(agreed, "rejected")
    people(agreed, "rejected", n(150))
    assert (version(agreed)["votes_status"], version(agreed)["flags"], tally(place)) == ("under_review", [], 60)
    assert (value(agreed, "rejected"), set(tasks(agreed, "reviewer"))) == (3, {"whole_form"})
    whole_form(agreed, votes(rejected=n(150)), "reviewer")
    assert (version(agreed)["votes_status"], version(agreed)["flags"]) == ("people_confirmed", ["over_register"])
    assert (value(agreed, "rejected"), tally(place)) == (150, 60)


def test_approval_over_the_register_covers_only_the_figures_approved(place: Place, agreed: str) -> None:
    ask(agreed, "total")
    reviewer(agreed, "total", n(100))
    ask(agreed, "rejected")
    people(agreed, "rejected", n(150))
    assert (value(agreed, "rejected"), set(tasks(agreed, "reviewer"))) == (3, {"whole_form"}), "that was not an approval"
    whole_form(agreed, votes(rejected=n(150)), "reviewer")
    reviewer(agreed, "rejected", n(160))
    assert (value(agreed, "rejected"), set(tasks(agreed, "reviewer"))) == (150, {"whole_form"})
    whole_form(agreed, votes(rejected=n(3)), "reviewer")
    assert (value(agreed, "rejected"), version(agreed)["flags"], tally(place)) == (3, [], 60)


def test_a_new_form_over_the_register_is_not_counted_until_a_reviewer_approves(place: Place, v: str) -> None:
    ask(v, "rejected", "doubt")
    with tx() as c:
        settle_ai(c, v, 1, {f: x for f, x in votes().items() if f != "rejected"})
    people(v, "rejected", n(150))
    assert (version(v)["votes_status"], version(v)["flags"], tally(place)) == ("needs_people", ["over_register"], 0)
    whole_form(v, votes(rejected=n(150)), "reviewer")
    assert (version(v)["votes_status"], tally(place)) == ("people_confirmed", 60)


def test_paper_register_figure_that_differs_is_flagged_and_still_counted(place: Place, agreed: str) -> None:
    ask(agreed, "registered")
    assert version(agreed)["flags"] == []
    people(agreed, "registered", n(50))  # fewer than the votes, but the register's own 200 is what counts
    assert (version(agreed)["votes_status"], version(agreed)["flags"]) == ("people_confirmed", ["differs_from_register"])
    assert (value(agreed, "registered"), tally(place)) == (50, 60)
    ask(agreed, "registered", "audit")
    people(agreed, "registered", n(200))
    assert version(agreed)["flags"] == []


def test_a_lower_register_holds_a_counted_form_until_a_reviewer_approves(place: Place, agreed: str) -> None:
    set_register(place, 90)
    assert (version(agreed)["votes_status"], tally(place)) == ("needs_people", 0)
    assert "over_register" in version(agreed)["flags"] and set(tasks(agreed, "reviewer")) == {"whole_form"}
    whole_form(agreed, votes(), "reviewer")
    assert (version(agreed)["votes_status"], tally(place)) == ("people_confirmed", 60)
    set_register(place, 80)
    assert tally(place) == 0, "the approval was for a register of 90"


def test_a_register_change_that_still_fits_keeps_the_form_counted(place: Place, agreed: str) -> None:
    set_register(place, 250)
    assert (version(agreed)["votes_status"], set(tasks(agreed)), tally(place)) == ("under_review", {"registered"}, 60)
