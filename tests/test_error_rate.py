"""How often the AI was wrong, from the random sample."""
import pytest
from sampling_kit import Election, confirm
from settle_kit import ask, n, people, votes, whole_form

from app import sampling, settle
from app.db import tx


def test_the_rate_counts_only_finished_forms_of_the_random_sample() -> None:
    e = Election(6, forms=4)
    e.trouble("candidate_1", "candidate_2")
    e.ask()
    order = e.ranked()
    confirm(order[0])
    people(order[1], "candidate_1", n(50))
    people(order[1], "candidate_2", n(50))
    people(order[4], "candidate_1", n(50))  # not in the sample
    people(order[4], "candidate_2", n(50))
    r = e.rate()
    assert (r["forms_checked"], r["forms_waiting"], r["numbers_checked"], r["numbers_wrong"]) == (1, 3, 6, 0)
    confirm(order[1])
    r = e.rate()
    assert (r["forms_checked"], r["forms_waiting"], r["numbers_checked"], r["numbers_wrong"], r["forms_wrong"]) == (2, 2, 12, 2, 1)
    assert (r["numbers"]["rate"], r["forms"]["rate"]) == (2 / 12, 1 / 2)


def test_mistakes_found_before_the_check_still_count() -> None:
    e = Election(2, forms=2)
    first, second = e.versions
    ask(first, "whole_form", "report", "whole_form")
    whole_form(first, votes(candidate_1=n(50), candidate_2=n(50)))
    with tx() as c:
        settle.reject_version(c, second, "wrong form", "reviewer")
    e.ask()
    r = e.rate()
    assert (r["forms_checked"], r["forms_wrong"], r["numbers_wrong"]) == (1, 1, 2), "a form that never was in the sample is not in it"


def test_a_form_found_unusable_is_wrong_in_every_number() -> None:
    e = Election(1, forms=1)
    [v] = e.versions
    e.ask()
    with tx() as c:
        settle.reject_version(c, v, "wrong form", "reviewer")
    r = e.rate()
    assert (r["forms_checked"], r["forms_not_usable"], r["forms_wrong"], r["numbers_wrong"], r["numbers_checked"]) == (1, 1, 1, 6, 6)


def test_a_replaced_form_that_was_not_finished_is_left_out() -> None:
    e = Election(1, forms=1)
    e.ask()
    with tx() as c:
        e.publish(c, e.forms[0])
    r = e.rate()
    assert (r["forms_checked"], r["forms_waiting"], r["numbers"]) == (0, 0, None)


@pytest.mark.parametrize(("wrong", "numbers", "forms", "low", "high"), [
    (0, 5000, 500, 0.0, 0.0076), (0, 10000, 1000, 0.0, 0.0038), (0, 20000, 2000, 0.0, 0.0019),
    (100, 10000, 1000, 0.0054, 0.0183), (10, 10, 1, 0.2065, 1.0),
])  # fmt: skip
def test_ranges_treat_a_form_as_one_observation(wrong: int, numbers: int, forms: int, low: float, high: float) -> None:
    r = sampling._rate(wrong, numbers, forms)
    assert r and (round(r["low"], 4), round(r["high"], 4)) == (low, high)
