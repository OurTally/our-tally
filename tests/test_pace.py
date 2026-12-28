"""How fast the queues are emptied: limits shared by all workers, and slowing down when the provider refuses."""
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest
from crash_kit import Workers, add, ended, job, noted, wait, workers
from health_kit import hook
from pace_kit import clean, limits, seconds_later, slow, speed, sql, start
from worker_kit import GOOD, ONE, TWO, Models, Place, costs, last_try, models, place, state

from app import health
from app.db import Row, tx
from app.jobs import LAST, RETRY, PutBack, enqueue, held, put_back
from app.workers import first_pass, pace

__all__ = ["clean", "hook", "models", "place", "workers"]


# Queues -------------------------------------------------------------------------------------------------------

def test_a_full_queue_leaves_jobs_in_their_place_and_does_not_stop_another(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, first_pass_per_minute="20")
    ids = [job(add())["id"] for _ in range(5)]
    assert [start()["id"] for _ in range(3)] == [*ids[:2], None]  # a tenth in six seconds
    sql("""INSERT INTO procrastinate_jobs (queue_name, task_name, args) VALUES ('second_pass', 'second_pass', '{}')""")
    assert start("second_pass")["id"]
    seconds_later(6)
    assert [start()["id"] for _ in range(2)] == ids[2:4]
    left = sql("SELECT status::text, attempts, scheduled_at FROM procrastinate_jobs WHERE id = %s", ids[4])
    assert left == [{"status": "todo", "attempts": 0, "scheduled_at": None}]


def test_no_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, first_pass_per_minute="0", ai_requests_per_minute="", ai_tokens_per_minute="0")
    for _ in range(30):
        add()
    assert all(start()["id"] for _ in range(30))


def test_a_job_is_not_started_before_its_models_have_room(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, first_pass_per_minute="", ai_requests_per_minute=f"{TWO}=10", ai_tokens_per_minute="")
    for _ in range(3):
        add()
    assert set(start()["held"]) == {ONE, TWO}
    assert start()["id"] is None
    assert sql("SELECT sum(uses)::int AS n FROM pace_use WHERE name = %s", ONE) == [{"n": 1}]  # nothing set aside in vain


# Models -------------------------------------------------------------------------------------------------------

def test_tokens_are_counted_as_the_longest_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, ai_requests_per_minute="", ai_tokens_per_minute="100000")
    pace.take("first_pass", "a", ONE, 90_000)
    with pytest.raises(pace.NoRoom) as full:
        pace.take("first_pass", "b", ONE, 20_000)
    assert 55 < full.value.seconds < 65
    seconds_later(64)
    pace.take("first_pass", "b", ONE, 150_000)  # larger than the limit: alone, or it would wait for ever
    with pytest.raises(pace.NoRoom):
        pace.take("first_pass", "c", ONE, 10)


def test_no_room_costs_nothing_and_counts_no_try(place: Place, models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, ai_requests_per_minute=f"{TWO}=1")
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    pace.take("first_pass", "another", TWO, 10)
    with pytest.raises(pace.NoRoom):
        first_pass.step(version, 1)
    assert costs(version) == [(ONE, True)]  # nothing was set aside for the other
    seconds_later(64)
    first_pass.step(version, 1)
    assert state(version)[0] == "ai_agreed" and [b["model"] for b in models.asked].count(ONE) == 1


def test_many_refusals_at_once_halve_the_speed_once_and_it_comes_back_slowly(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, ai_requests_per_minute="100", ai_tokens_per_minute="")
    for n in range(8):
        pace.take("first_pass", str(n), ONE, 10)
    waits = [slow(sent_ago=5, wait="30") for _ in range(8)]
    assert all(w and 29 < w < 32 for w in waits) and speed() == 40  # half of 80 a minute
    with pytest.raises(pace.NoRoom):
        pace.take("first_pass", "x", ONE, 10)
    add()
    assert start()["id"] is None
    seconds_later(31)
    assert start()["id"]
    seconds_later(60)
    assert 49 <= speed() <= 51
    seconds_later(300)
    assert speed() == 100


def test_an_error_of_one_form_slows_nobody_else(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, ai_requests_per_minute="100")
    assert [slow(code=500, version="bad") for _ in range(3)] == [None] * 3
    assert speed() == 100
    assert slow(code=502, version="other") and speed() < 100


def test_a_provider_that_says_it_is_overloaded_is_believed_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, ai_requests_per_minute="100")
    assert 8 < (slow(code=503, wait="9") or 0) < 11 and speed() < 100


def test_a_place_counts_from_the_moment_of_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, first_pass_per_minute="", ai_requests_per_minute="1", ai_tokens_per_minute="")
    version = add()
    row = sql("SELECT (s.job).id, s.held, s.held_at FROM start_job('first_pass', NULL) s")[0]
    held["first_pass", version, ONE] = row["held"][ONE], row["held_at"] - timedelta(seconds=49)
    seconds_later(49)  # preparing took that long
    pace.take("first_pass", version, ONE, 10)
    seconds_later(12)
    with pytest.raises(pace.NoRoom):
        pace.take("first_pass", "another", ONE, 10)


def test_a_chore_does_not_wait_for_the_ai_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, first_pass_per_minute="1")
    slow(wait="300")
    sql("SELECT pace_add('first_pass', date_trunc('second', now()), 1, 0)")
    add()
    chore = sql("INSERT INTO procrastinate_jobs (queue_name, task_name, args, priority) VALUES ('first_pass', 'chore', '{}', 5) RETURNING id")[0]
    assert start() == {"id": chore["id"], "held": {}} and start()["id"] is None


def test_a_date_to_wait_for() -> None:
    assert 50 < (pace.seconds(format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)) or 0) <= 60
    assert pace.seconds("") is None is pace.seconds("soon")


@pytest.mark.parametrize("reply", [httpx.Response(429, headers={"Retry-After": "40"}),
                                   httpx.Response(200, json={"error": {"code": 429, "message": "slow down"}}, headers={"Retry-After": "40"})])
def test_a_refusal_puts_the_form_back_and_health_says_so(place: Place, models: Models, monkeypatch: pytest.MonkeyPatch, reply: Any) -> None:
    limits(monkeypatch)
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [reply]}
    with pytest.raises(PutBack) as e:
        last_try(version)
    assert 39 < e.value.seconds < 42 and state(version)[0] == "preprocessed"
    seen = {m["model"]: m for m in health.status()["ai_models"]}
    assert seen[TWO]["slowed_down_until"] and seen[TWO]["why"] == "OpenRouter answered 429" and not seen[ONE]["slowed_down_until"]


# Real workers -------------------------------------------------------------------------------------------------

FAST = {"AI_REQUESTS_PER_MINUTE": "", "AI_TOKENS_PER_MINUTE": "", "FIRST_PASS_PER_MINUTE": "300"}


def test_three_workers_together_stay_under_the_limit_also_when_one_dies(workers: Workers) -> None:
    versions = [add() for _ in range(140)]
    all_three = [workers.start("0", jobs=5, **FAST) for _ in range(3)]
    wait(lambda: sum(len(noted(v)) for v in versions) >= 60, 40)
    all_three[0].kill()
    wait(lambda: all(ended(v)() for v in versions), 90)
    assert all(noted(v).count("end") == 1 for v in versions)
    most = one_row("""SELECT max(n) AS n FROM (SELECT count(*) OVER (ORDER BY at RANGE BETWEEN interval '5 s' PRECEDING AND CURRENT ROW) AS n
                      FROM crash_log WHERE what = 'start') x""")["n"]
    assert 20 <= most <= 31  # a tenth of 300 in six seconds
    assert len({r["pid"] for r in sql("SELECT DISTINCT pid FROM crash_log")}) == 3


def one_row(text: str) -> Row:
    return sql(text)[0]


def test_a_job_put_back_keeps_its_place_and_its_tries(workers: Workers) -> None:
    decision = RETRY.get_retry_decision(exception=PutBack(3), job=type("Job", (), {"id": 1, "attempts": 4})())
    assert put_back.pop(1) == 3
    assert decision is not None  # also at the last try
    first, second = add(), add()
    ids = [job(v)["id"] for v in (first, second)]
    sql("UPDATE procrastinate_jobs SET status = 'doing' WHERE id = %s", ids[0])
    sql("SELECT put_job_back(%s, 0)", ids[0])
    assert (job(first)["status"], job(first)["attempts"], start()["id"]) == ("todo", 0, ids[0])
    add(first)  # asked for again while it runs
    sql("SELECT put_job_back(%s, 0)", ids[0])
    assert sorted(r["s"] for r in sql("SELECT status::text AS s FROM procrastinate_jobs WHERE args->>'version_id' = %s", first)) == ["aborted", "todo"]




def test_remarks_wait_for_every_vote(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, second_pass_jobs="4")
    version = place.version()
    with tx() as c:
        for n in range(1, 5):
            enqueue(c, "officer_remarks", version, n, priority=LAST)
        enqueue(c, "first_pass", version, 1)
    assert start("second_pass")["id"] is None
    assert start("first_pass")["id"]
    assert [bool(start("second_pass")["id"]) for _ in range(3)] == [True, True, False], "half of the places stay free"
    with tx() as c:
        enqueue(c, "second_pass", version, 1, priority=10)
    assert start("second_pass")["held"]
