"""The first pass, with every AI call faked by a stub transport."""
from typing import Any

import httpx
import pytest
from psycopg.types.json import Jsonb
from worker_kit import (
    FIELDS,
    GOOD,
    NUMBERS,
    ONE,
    STRONG,
    TWO,
    Models,
    Place,
    both_steps,
    clean_settings,
    costs,
    escalate,
    jobs,
    last_try,
    models,
    one,
    place,
    set_,
    shown,
    state,
)

from app import settle
from app.db import tx
from app.workers import first_pass, second_pass
from app.workers.openrouter import TryAgain

__all__ = ["clean_settings", "models", "place"]


def test_two_models_agree_and_the_form_settles_once(place: Place, models: Models) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD | {"candidate_1": "60"}]}
    first_pass.step(version, 1)
    assert state(version) == ("ai_agreed", NUMBERS, set())
    assert costs(version) == sorted([(ONE, True), (TWO, True)])
    first_pass.step(version, 1)  # the job runs again
    assert len(models.asked) == 2
    by_model = {b["model"]: b for b in models.asked}
    pictures = {m: sum(p["type"] == "image_url" for p in b["messages"][0]["content"]) for m, b in by_model.items()}
    assert pictures == {ONE: 1, TWO: len(FIELDS)}  # different views
    assert all("2 candidates" in b["messages"][0]["content"][0]["text"] and b["provider"]["data_collection"] == "deny"
               for b in models.asked)


def test_a_repeated_job_reuses_saved_answers(place: Place, models: Models) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [httpx.Response(429), GOOD]}
    with pytest.raises(TryAgain):
        first_pass.step(version, 1)
    assert state(version)[0] == "preprocessed"
    first_pass.step(version, 1)
    assert state(version)[0] == "ai_agreed"
    assert [b["model"] for b in models.asked].count(ONE) == 1
    assert sorted(costs(version)) == sorted([(ONE, True), (TWO, False), (TWO, True)])


@pytest.mark.parametrize("outage", [httpx.Response(502), httpx.ReadTimeout("slow")])  # 429 and 503: tests/test_pace.py
def test_an_outage_never_moves_a_form_on(place: Place, models: Models, clean_settings: None, outage: Any) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [outage]}
    for _ in range(6):  # a long outage: the records of earlier waits do not pile up
        last_try(version)
        with tx() as c:
            c.execute("UPDATE procrastinate_jobs SET status = 'succeeded' WHERE args->>'version_id' = %s", (version,))
    last_try(version)
    assert state(version) == ("preprocessed", {}, set())
    assert [j["status"] for j in jobs(version, "first_pass")] == ["todo"]
    assert [b["model"] for b in models.asked].count(ONE) == 1


@pytest.mark.parametrize("bad", ["no json", {}, GOOD | {"candidate_1": None, "candidate_2": None},
                                 {f: v for f, v in GOOD.items() if f != "candidate_2"}, httpx.Response(400)])
def test_an_answer_with_the_wrong_shape_is_refused(place: Place, models: Models, bad: Any) -> None:
    version = place.ready()
    models.answers = {ONE: [bad], TWO: [GOOD]}
    both_steps(version)
    assert state(version) == ("escalated", {}, set())
    assert costs(version) == sorted([(ONE, False)] * 2 + [(TWO, True)] * 2)  # once for each kind of picture


def test_nothing_happens_for_an_old_generation(place: Place, models: Models) -> None:
    version = place.ready()
    with tx() as c:
        settle.reprocess(c, version, "test")
    first_pass.step(version, 1)
    second_pass.step(version, 1)
    assert not models.asked


@pytest.mark.parametrize("why", ["switched off", httpx.Response(402), httpx.Response(404, json={"error": {"message":
    "No endpoints found"}}), httpx.Response(403, json={"error": {"message": "Key limit exceeded"}}), "other model"])
def test_paused_work_waits_and_staff_are_told(place: Place, models: Models, clean_settings: None, why: Any) -> None:
    version = place.ready()
    answer = httpx.Response(200, json={"model": "other/model", "choices": [], "usage": {"cost": 0.001}}) if why == "other model" else why
    models.answers = {ONE: [answer], TWO: [answer]}
    if why == "switched off":
        set_("model_calls_on", False)
    last_try(version)
    assert jobs(version, "first_pass") == [{"status": "todo", "waits": True}] and state(version)[0] == "preprocessed"
    asked = len(models.asked)
    last_try(version)  # nobody is asked while calls are paused
    assert len(models.asked) == asked and bool(asked) == (why != "switched off")
    with tx() as c:
        told = c.execute("SELECT value FROM settings WHERE key = 'ai_paused'").fetchone()
    assert bool(told) == (why != "switched off") and "secret-key" not in str(told)


def test_both_models_read_the_original_when_they_disagree(place: Place, models: Models) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD | {"candidate_1": "80"}, GOOD], TWO: [GOOD]}
    first_pass.step(version, 1)
    assert state(version)[0] == "preprocessed" and len(jobs(version, "first_pass")) == 1
    first_pass.step(version, 1)
    assert state(version) == ("ai_agreed", NUMBERS, set())
    assert sorted(shown(b)[0] for b in models.asked[:2]) == ["row", "table"]
    assert [shown(b) for b in models.asked[2:]] == [["page"], ["page"]]
    with tx() as c:
        rows = c.execute("SELECT raw->>'picture' AS p, raw->>'look' AS look FROM readings WHERE version_id = %s ORDER BY id", (version,))
        assert [(r["p"], r["look"]) for r in rows] == [("prepared", "plain-1")] * 2 + [("original", "none")] * 2


def test_the_original_can_be_switched_off(place: Place, models: Models, clean_settings: None) -> None:
    set_("read_original_on", False)
    version = place.ready()
    models.answers = {ONE: [GOOD | {"candidate_1": "80"}], TWO: [GOOD]}
    first_pass.step(version, 1)
    assert state(version)[0] == "escalated" and len(models.asked) == 2


def test_a_model_never_agrees_with_itself(place: Place, models: Models) -> None:
    version = escalate(place, models, "no json", GOOD, "no json")
    assert state(version) == ("needs_people", {}, {"whole_form"})


def test_a_value_contradicted_by_a_later_step_goes_to_people(place: Place, models: Models) -> None:
    version = place.ready()
    later = GOOD | {"objected": "1"}
    models.answers = {ONE: [GOOD | {"candidate_1": "80"}, later], TWO: [GOOD, later], STRONG: [later]}
    both_steps(version)
    second_pass.step(version, 1)
    status, settled, asked = state(version)
    assert (status, asked) == ("needs_people", {"objected"}) and settled["candidate_1"] == 60


def test_two_models_against_one_do_not_settle_a_number_no_sum_checks(place: Place, models: Models) -> None:
    zero = GOOD | {"rejected": "0"}  # seen on a real form that says 6
    version = escalate(place, models, zero, GOOD | {"rejected": "6"}, zero)
    status, settled, asked = state(version)
    assert (status, asked) == ("needs_people", {"rejected"}) and "rejected" not in settled


def test_a_new_generation_is_read_afresh(place: Place, models: Models) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    first_pass.step(version, 1)
    new = GOOD | {"candidate_1": "50", "candidate_2": "50"}
    models.answers = {ONE: [new], TWO: [new]}
    with tx() as c:
        prep = one(c, "SELECT prep FROM form_versions WHERE id = %s", version)["prep"]
        assert settle.reprocess(c, version, "test") == 2 and settle.advance(c, version, 2, "preprocessed")
        c.execute("UPDATE form_versions SET prep = %s WHERE id = %s", (Jsonb(prep), version))
    first_pass.step(version, 2)
    assert state(version)[1]["candidate_1"] == 50 and len(models.asked) == 4
    with tx() as c:
        rows = c.execute("""SELECT DISTINCT r.generation FROM field_results f JOIN readings r ON r.id = ANY(f.reading_ids)
                            WHERE f.version_id = %s""", (version,)).fetchall()
    assert [r["generation"] for r in rows] == [2]


@pytest.mark.parametrize("nothing", ["", "-", "?"])
def test_an_answer_that_says_all_is_empty_never_counts_where_there_is_writing(place: Place, models: Models, nothing: str) -> None:
    version = place.ready()
    empty = GOOD | {f: nothing for f in ("candidate_1", "candidate_2", "total", "valid")}
    models.answers = {ONE: [empty], TWO: [empty], STRONG: [empty]}
    both_steps(version)
    second_pass.step(version, 1)
    assert state(version) == ("needs_people", {}, {"whole_form"})
    assert not any(ok for _, ok in costs(version))
    with tx() as c:
        assert one(c, "SELECT count(*) AS n FROM reading_values v JOIN readings r ON r.id = v.reading_id WHERE version_id = %s", version)["n"] == 0


def test_rows_that_do_not_fit_are_not_shown_to_the_second_model(place: Place, models: Models) -> None:
    version = place.ready(rows_fit=False)
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    first_pass.step(version, 1)
    assert [shown(b) for b in models.asked] == [["table"], ["table"]] and state(version)[0] == "ai_agreed"


def test_a_form_without_a_crop_is_read_from_the_original(place: Place, models: Models) -> None:
    version = place.ready(gate=False, table=None, crops={})
    models.answers = {ONE: [GOOD], TWO: [GOOD], STRONG: [GOOD]}
    first_pass.step(version, 1)
    second_pass.step(version, 1)
    assert [shown(b) for b in models.asked] == [["page"]] * 3
