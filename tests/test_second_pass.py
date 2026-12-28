"""The stronger model, and what goes to people."""
from typing import Any

import pytest
from worker_kit import (
    GOOD,
    NUMBERS,
    ONE,
    STRONG,
    TWO,
    Models,
    Place,
    both_steps,
    clean_settings,
    escalate,
    models,
    one,
    place,
    shown,
    state,
)

from app import health
from app.config import settings
from app.db import tx
from app.workers import first_pass, openrouter, second_pass, spending, steps
from app.workers.form import load
from app.workers.questions import both_question, station_table_question

__all__ = ["clean_settings", "models", "place"]


def test_a_stronger_model_breaks_the_tie(place: Place, models: Models) -> None:
    version = escalate(place, models, GOOD | {"candidate_1": "80"}, GOOD, GOOD)
    assert state(version) == ("ai_agreed", NUMBERS, set())


def test_people_get_only_the_doubtful_field(place: Place, models: Models) -> None:
    version = escalate(place, models, GOOD | {"rejected": "8"}, GOOD | {"rejected": "5"}, GOOD | {"rejected": "?"})
    status, settled, asked = state(version)
    assert (status, asked) == ("needs_people", {"rejected"})
    assert settled == {f: v for f, v in NUMBERS.items() if f != "rejected"}


def test_one_line_through_empty_boxes_asks_nobody(place: Place, models: Models) -> None:
    """The ink check sees the line in one box and not in the other. In the other, one model says empty, the next dash."""
    version = place.ready(empty_boxes=["disputed"])
    models.answers = {ONE: [GOOD | {"objected": "-", "disputed": "-"}], TWO: [GOOD | {"objected": "-", "disputed": ""}]}
    both_steps(version)
    assert state(version) == ("ai_agreed", NUMBERS | {"objected": None, "disputed": None}, set())
    with tx() as c:
        prep = one(c, "SELECT prep FROM form_versions WHERE id = %s", version)["prep"]
    assert prep["dash_on_ink"] == ["objected"], "kept, to find these again"


REJECTED = int(GOOD["rejected"])
PADDED = {f: f"{v:03}" for f, v in NUMBERS.items() if v is not None}
SLIP = PADDED | {f: str(NUMBERS[f] + REJECTED) for f in ("total", "valid")}


@pytest.mark.parametrize("wrong", [("total", "valid"), ("total",), ("valid",)])
def test_rejected_ballots_in_a_total_are_tallied_and_said_without_a_third_model(place: Place, models: Models, wrong: Any) -> None:
    slip = PADDED | {f: SLIP[f] for f in wrong}
    version = place.ready(ink_at_border=[])
    models.answers = {ONE: [slip], TWO: [slip]}
    both_steps(version)
    assert state(version) == ("ai_agreed", {f: int(v) for f, v in slip.items()}, set())
    with tx() as c:
        assert one(c, "SELECT flags FROM form_versions WHERE id = %s", version)["flags"] == ["total_includes_rejected"]


@pytest.mark.parametrize("other", [{"candidate_1": "?"}, {"candidate_1": "061"}, {"rejected": "?"}, {"rejected": "009"}, {"total": "?"}])
def test_rejected_ballots_in_a_total_need_two_models_that_agree_on_every_number(place: Place, models: Models, other: Any) -> None:
    status, settled, asked = state(escalate(place, models, SLIP, SLIP | other, SLIP | other, ink_at_border=[]))
    assert status == "needs_people" and asked >= {*other} and not asked & set(settled)


PAPER = PADDED | {"total": "901", "valid": "901"}


@pytest.mark.parametrize(("other", "prep", "third"), [
    ({}, {}, False), ({"rejected": "009"}, {}, True), ({}, {"ink_at_border": None}, True), ({}, {"empty_boxes": ["candidate_1"]}, True),
    ({}, {"gate": False}, True)])
def test_a_third_model_is_asked_only_when_a_digit_is_in_doubt(place: Place, models: Models, other: Any, prep: Any, third: bool) -> None:
    """The paper does not add up. Both models read it alike, or one of them reads one number of one picture differently."""
    zero = PAPER | {"candidate_1": "000"}
    version = place.ready(**{"ink_at_border": [], "empty_boxes": []} | prep) if prep.get("ink_at_border", 1) is not None else place.ready(
        ink_at_border=["candidate_1"], empty_boxes=[])
    models.answers = {ONE: [zero], TWO: [zero, zero | other], STRONG: [zero]}
    both_steps(version)
    second_pass.step(version, 1)
    assert (STRONG in {b["model"] for b in models.asked}) == third
    status, _, asked = state(version)
    assert status == "needs_people" and {"total", "valid"} <= asked


@pytest.mark.parametrize(("border", "text"), [(["candidate_2"], "000"), ([], "00"), (None, "000")])
def test_a_one_lost_on_the_border_is_not_taken_for_a_rejected_ballot(place: Place, models: Models, border: Any, text: str) -> None:
    """Candidate 2 has 2 votes that no model saw, and 2 ballots were rejected."""
    seen = PADDED | {"candidate_1": "100", "candidate_2": text, "total": "102", "valid": "102", "rejected": "002"}
    status, _, asked = state(escalate(place, models, seen, seen, seen, **({} if border is None else {"ink_at_border": border})))
    assert status == "needs_people" and {"candidate_1", "candidate_2"} <= asked


@pytest.mark.parametrize("field", [f for f in GOOD if f not in ("objected", "disputed")])
def test_a_line_on_writing_goes_to_people_in_every_box_that_matters(place: Place, models: Models, field: str) -> None:
    line = GOOD | {field: "-"}
    status, settled, asked = state(escalate(place, models, line, line, line))
    assert status == "needs_people" and field in asked and field not in settled


def test_a_blank_total_filled_in_by_every_model_goes_to_people(place: Place, models: Models) -> None:
    version = escalate(place, models, GOOD, GOOD, GOOD, empty_boxes=["total"])
    status, settled, asked = state(version)
    assert status == "needs_people" and "total" in asked and "total" not in settled


def test_a_register_misread_by_every_model_goes_to_people(place: Place, models: Models) -> None:
    wrong = GOOD | {"registered": "2000"}
    version = escalate(place, models, wrong, wrong, wrong)
    status, settled, asked = state(version)
    assert (status, asked) == ("needs_people", {"registered"}) and "registered" not in settled


def test_without_an_ink_check_the_total_always_goes_to_people(place: Place, models: Models) -> None:
    version = escalate(place, models, GOOD, GOOD, GOOD, gate=False, table=None, crops={})
    status, settled, asked = state(version)
    assert (status, asked) == ("needs_people", {"total"}) and settled["candidate_1"] == 60


def test_cheap_models_alone_are_not_enough_without_good_crops(place: Place, models: Models) -> None:
    version = escalate(place, models, GOOD, GOOD, "no json", gate=False, table=None, crops={})
    assert state(version) == ("needs_people", {}, {"whole_form"})


def test_another_station_on_the_paper_is_not_counted(place: Place, models: Models) -> None:
    version = place.ready(other_station=True)
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    first_pass.step(version, 1)
    status, _, asked = state(version)
    assert (status, asked) == ("needs_people", set())
    with tx() as c:
        assert one(c, "SELECT field, state FROM tasks WHERE version_id = %s", version) == {"field": "station", "state": "reviewer"}


def test_the_second_pass_sees_the_original_and_the_crop_and_nothing_else(place: Place, models: Models) -> None:
    version = escalate(place, models, GOOD | {"rejected": "8"}, GOOD, GOOD)
    assert shown(models.asked[-1]) == ["page", "table"]
    with tx() as c:
        prep = one(c, "SELECT prep FROM form_versions WHERE id = %s", version)["prep"]
    assert prep["evidence"] == {"rejected": {"writing": True}}


OPUS = openrouter.OPUS.name


def in_steps(place: Place, models: Models, first: Any, opus: Any) -> tuple[str, list[str]]:
    """The second pass set to two models."""
    version = place.ready()
    models.answers = {ONE: [GOOD | {"rejected": "?"}], TWO: [GOOD], STRONG: [first], OPUS: [opus]}
    both_steps(version)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(second_pass, "SECOND", (openrouter.ASTRA, openrouter.OPUS))
        second_pass.step(version, 1)
    return version, [b["model"] for b in models.asked[4:]]


def test_the_second_strong_model_is_not_asked_when_the_first_settles_the_form(place: Place, models: Models) -> None:
    version, asked = in_steps(place, models, GOOD, GOOD)
    assert asked == [STRONG] and state(version) == ("ai_agreed", NUMBERS, set())


@pytest.mark.parametrize("first", [GOOD | {"rejected": "?"}, "no json"])
def test_the_second_strong_model_is_asked_when_doubt_is_left(place: Place, models: Models, first: Any) -> None:
    version, asked = in_steps(place, models, first, GOOD)
    assert asked == [STRONG, OPUS] and state(version) == ("ai_agreed", NUMBERS, set())


def test_the_two_strong_models_never_confirm_each_other(place: Place, models: Models) -> None:
    version, asked = in_steps(place, models, GOOD | {"rejected": "8"}, GOOD | {"rejected": "8"})
    assert asked == [STRONG, OPUS]
    status, settled, people = state(version)
    assert (status, people) == ("needs_people", {"rejected"}) and settled["candidate_1"] == 60


@pytest.mark.parametrize("form_type", ["36A", "36B"])
def test_the_limits_leave_room_for_every_step(place: Place, models: Models, clean_settings: None, form_type: str) -> None:
    """The most a call can cost is set aside before it is made, and replaced by the real cost after it."""
    form = load(place.ready(form_type), 1, ["preprocessed"])
    assert form
    q = both_question(form) if form_type == "36A" else station_table_question(form, "both", "second")
    first = 0.02 if form_type == "36A" else 2 * sum(openrouter.most(m, q.prompt, [b""], 5000) for m in openrouter.FIRST_PASS)
    second = [openrouter.most(m, q.prompt, [jpeg for _, jpeg in q.pictures], min(q.max_tokens, m.longest) if q.think else q.max_tokens)
              for m in openrouter.SECOND_PASS]
    with tx() as c:
        daily = steps.setting(c, "ai_daily_limit_usd", None)
    assert first + sum(second) < spending.limit(form) and daily == 25


def test_a_model_too_expensive_for_the_limit_is_passed_over_and_the_worker_says_so(
        place: Place, models: Models, clean_settings: None, monkeypatch: pytest.MonkeyPatch) -> None:
    assert spending.never_asked(openrouter.FIRST_PASS, openrouter.SECOND_PASS) == []
    monkeypatch.setattr(settings, "ai_form_limit_usd", 0.2)
    assert [w.split()[0] for w in spending.never_asked(openrouter.FIRST_PASS, (openrouter.ASTRA, openrouter.OPUS))] == [STRONG]
    assert health.status()["ai_never_asked"]
    version, asked = in_steps(place, models, GOOD, GOOD)
    assert asked == [OPUS] and state(version)[0] == "ai_agreed"
