"""What AI may cost, and what an outage costs."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import httpx
import pytest
from worker_kit import (
    GOOD,
    ONE,
    STRONG,
    TWO,
    Models,
    Place,
    both_steps,
    clean_settings,
    escalate,
    jobs,
    last_try,
    models,
    one,
    place,
    set_,
    state,
)

from app.config import settings
from app.db import tx
from app.workers import first_pass, openrouter, reading, second_pass, spending
from app.workers.form import Form, load
from app.workers.openrouter import Paused, PermanentError, TryAgain

__all__ = ["clean_settings", "models", "place"]


def loaded(place: Place) -> Form:
    form = load(place.ready(), 1, ["preprocessed"])
    assert form
    return form


def test_parallel_jobs_cannot_pass_the_daily_limit(models: Models, clean_settings: None, monkeypatch: pytest.MonkeyPatch) -> None:
    cheap = openrouter.DEEPSEEK, openrouter.QWEN
    monkeypatch.setattr(first_pass, "FIRST", cheap)
    set_("ai_daily_limit_usd", 0.01)
    versions = [Place(["Ann One", "Bob Two"]).ready() for _ in range(20)]
    models.answers = {m.name: [GOOD] for m in cheap}
    with ThreadPoolExecutor(20) as pool:
        list(pool.map(last_try, versions))
    with tx() as c:
        spent = one(c, "SELECT sum(usd) AS usd FROM costs")["usd"]
    assert 0 < spent <= 0.01 and 0 < len(models.asked) <= 10
    assert all(state(v)[0] in ("preprocessed", "ai_agreed") for v in versions)
    assert {state(v)[0] for v in versions if jobs(v, "first_pass")} == {"preprocessed"}


def test_a_form_that_costs_too_much_goes_to_people(place: Place, models: Models, clean_settings: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ai_form_limit_usd", 0.0001)
    version = escalate(place, models, GOOD, GOOD, GOOD)
    assert state(version) == ("needs_people", {}, {"whole_form"}) and not models.asked


def test_a_call_that_may_have_been_charged_counts_in_full(place: Place, models: Models) -> None:
    version = place.ready()
    models.answers = {ONE: [httpx.ReadTimeout("slow")], TWO: [httpx.ConnectError("down")]}
    with pytest.raises(TryAgain):
        first_pass.step(version, 1)
    with tx() as c:
        rows = {r["model"]: r for r in c.execute("SELECT * FROM costs WHERE version_id = %s", (version,))}
    assert rows[ONE]["billed_to"] == "unknown" and rows[ONE]["usd"] > 0.002 and rows[TWO]["usd"] == 0


def test_a_form_that_hangs_while_others_are_read_moves_on(place: Place, models: Models, clean_settings: None) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    first_pass.step(Place(["Ann One", "Bob Two"]).ready(), 1)
    models.answers = {ONE: [GOOD], TWO: [httpx.ReadTimeout("slow")]}
    for _ in range(6):
        last_try(version)
    assert state(version)[0] == "escalated" and [b["model"] for b in models.asked[2:]].count(TWO) == 3


def test_an_unusable_answer_is_never_bought_twice(place: Place, models: Models) -> None:
    version = place.ready()
    models.answers = {ONE: ["no json"], TWO: [httpx.Response(503)]}
    for _ in range(3):
        with pytest.raises(TryAgain):
            first_pass.step(version, 1)
    assert [b["model"] for b in models.asked].count(ONE) == 1


def test_the_running_total_follows_the_real_costs(models: Models, clean_settings: None) -> None:
    def total() -> tuple[float, float]:
        with tx() as c:
            r = one(c, """SELECT (SELECT coalesce(sum(usd), 0) FROM costs) AS costs, (SELECT value FROM settings
                          WHERE key = 'ai_spent_today') AS kept""")
        return float(r["costs"]), float(r["kept"]["usd"])

    models.answers = {ONE: [GOOD], TWO: [httpx.ReadTimeout("slow")]}  # one known cost, and one nobody told us
    last_try(Place(["Ann One", "Bob Two"]).ready())
    costs, kept = total()
    assert costs > 0.001 and abs(costs - kept) < 1e-9
    set_("ai_spent_today", {"day": "2027-01-01", "usd": 99})  # a new day begins
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    last_try(Place(["Ann One", "Bob Two"]).ready())
    costs, kept = total()
    assert abs(costs - kept) < 1e-9


@pytest.mark.parametrize(("form_type", "most"), [("35A", 0.30), ("35B", 2), ("35C", 2)])
def test_a_long_table_may_cost_more_than_a_station_form(place: Place, form_type: str, most: float) -> None:
    form = replace(loaded(place), form_type=form_type)
    spending.reserve(form, "first_pass", reading.FIRST[0], most - 0.01)
    with tx() as c:
        c.execute("UPDATE costs SET billed_to = 'openrouter' WHERE version_id = %s", (form.version_id,))
    with pytest.raises(PermanentError):
        spending.reserve(form, "first_pass", reading.FIRST[0], 0.02)


def test_one_call_without_an_answer_does_not_hold_up_the_form(place: Place, clean_settings: None) -> None:
    form = loaded(place)
    spending.reserve(form, "second_pass", reading.SECOND[0], 0.25)
    spending.reserve(form, "second_pass", reading.SECOND[0], 0.25)  # the one more try
    with pytest.raises(TryAgain):
        spending.reserve(form, "second_pass", reading.SECOND[0], 0.25)
    spending.reserve(form, "first_pass", reading.FIRST[0], 0.05)  # the others go on
    with tx() as c:
        assert float(one(c, "SELECT sum(usd) AS usd FROM costs WHERE version_id = %s", form.version_id)["usd"]) == 0.55  # booked in full
    set_("ai_daily_limit_usd", 0.6)
    with pytest.raises(Paused):
        spending.reserve(loaded(Place(["Ann One", "Bob Two"])), "second_pass", reading.SECOND[0], 0.25)


def test_doubtful_boxes_go_to_people_when_the_strong_model_cannot_be_reached(place: Place, models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    """As on the live run: the connection broke twice, and what the two calls may have cost left no room for a third."""
    monkeypatch.setattr(settings, "ai_form_limit_usd", 0.30)
    monkeypatch.setattr(openrouter, "most", lambda model, *_: 0.24 if model in reading.SECOND else 0.01)
    version = place.ready()
    models.answers = {ONE: [GOOD | {"rejected": "8"}], TWO: [GOOD], STRONG: [httpx.ReadError("reset")]}
    both_steps(version)
    assert state(version)[0] == "escalated"
    for _ in range(2):
        with pytest.raises(TryAgain):
            second_pass.step(version, 1)
        assert state(version)[0] == "escalated"
    second_pass.step(version, 1)
    status, settled, asked = state(version)
    assert (status, asked) == ("needs_people", {"rejected"}) and "candidate_1" in settled
