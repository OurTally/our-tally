"""AI looks again at what somebody marked as wrong, and changes nothing."""
from typing import Any

import httpx
import pytest
from worker_kit import (
    FIELDS,
    GOOD,
    NUMBERS,
    ONE,
    STRONG,
    TWO,
    Models,
    Place,
    escalate,
    models,
    one,
    place,
    state,
)

from app import settle
from app.config import settings
from app.db import Row, tx
from app.workers import first_pass, second_pass
from app.workers.openrouter import TryAgain

__all__ = ["models", "place"]


def marked(place: Place, models: Models, kind: str, field: str, seen: Any) -> tuple[str, Row]:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD], STRONG: [seen]}
    first_pass.step(version, 1)
    with tx() as c:
        task = settle.open_task(c, version, kind, field, "report")
    before = state(version)
    second_pass.step(version, 1)
    assert state(version) == before and before[:2] == ("under_review", NUMBERS)
    with tx() as c:
        return version, one(c, "SELECT * FROM tasks WHERE id = %s", task)


@pytest.mark.parametrize(("seen", "priority"), [("061", 1), ("60", 2)])
def test_a_mark_makes_the_ai_look_again_but_change_nothing(place: Place, models: Models, seen: str, priority: int) -> None:
    version, task = marked(place, models, "number", "candidate_1", {"candidate_1": seen})
    assert task["ai_recheck"] == {"candidate_1": {"as_written": seen, "value": int(seen), "mark": "written"}}
    assert (task["priority"], task["state"], task["ai_look"]) == (priority, "open", "done")
    with tx() as c:
        late = settle.open_task(c, version, "number", "rejected", "report")
    second_pass.step(version, 1)  # a second mark does not pay for another look, and goes straight on to helpers
    assert len(models.asked) == 3
    with tx() as c:
        assert one(c, "SELECT ai_look FROM tasks WHERE id = %s", late)["ai_look"] == "gave_up"


def test_a_mark_on_the_station_notes_the_code_seen(place: Place, models: Models) -> None:
    _, task = marked(place, models, "station", "station", {"station": "004019009404301"})
    assert task["ai_recheck"]["station"]["as_written"] == "004019009404301" and task["priority"] == 1


def test_a_mark_on_the_whole_form_reads_everything(place: Place, models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ai_form_limit_usd", 1)
    _, task = marked(place, models, "whole_form", "whole_form", GOOD | {"station": place.code})
    assert set(task["ai_recheck"]) == {*FIELDS, "station"} and task["priority"] == 2


def test_a_marked_form_without_money_for_another_look_goes_to_people(
        place: Place, models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    first_pass.step(version, 1)
    monkeypatch.setattr(settings, "ai_form_limit_usd", 0.0001)  # used up
    with tx() as c:
        settle.open_task(c, version, "whole_form", "whole_form", "report")
    second_pass.step(version, 1)
    assert state(version) == ("under_review", NUMBERS, {"whole_form"}) and len(models.asked) == 2  # its votes stay counted
    with tx() as c:
        task = one(c, "SELECT * FROM tasks WHERE version_id = %s", version)
    assert (task["state"], task["ai_look"]) == ("open", "gave_up")


@pytest.mark.parametrize("bad", ["no json", httpx.ReadTimeout("slow")])
def test_a_look_that_may_have_been_charged_is_given_up(place: Place, models: Models, bad: Any) -> None:
    version, task = marked(place, models, "number", "total", bad)
    assert (task["ai_recheck"], task["ai_look"]) == (None, "gave_up")
    second_pass.step(version, 1)
    assert len(models.asked) == 3


def test_a_look_refused_as_busy_is_tried_again(place: Place, models: Models) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD], STRONG: [httpx.Response(429), {"total": "100"}]}
    first_pass.step(version, 1)
    with tx() as c:
        task = settle.open_task(c, version, "number", "total", "report")
    with pytest.raises(TryAgain):
        second_pass.step(version, 1)
    second_pass.step(version, 1)
    with tx() as c:
        assert one(c, "SELECT ai_recheck AS a FROM tasks WHERE id = %s", task)["a"]["total"]["value"] == 100


def test_a_form_that_was_escalated_and_waits_for_people_still_gets_its_look(place: Place, models: Models) -> None:
    version = escalate(place, models, GOOD | {"rejected": "8"}, GOOD | {"rejected": "5"}, GOOD | {"rejected": "?"})
    models.answers[STRONG] = [{"candidate_1": "61"}]
    with tx() as c:
        task = settle.open_task(c, version, "number", "candidate_1", "report")
    before = state(version)
    second_pass.step(version, 1)
    with tx() as c:
        assert one(c, "SELECT ai_look FROM tasks WHERE id = %s", task)["ai_look"] == "done"
    assert state(version) == before and before[0] == "needs_people"
