"""The settings that limit how fast work is done, and what staff see of it."""
import pytest
from crash_kit import ROOT, add
from pace_kit import clean, limits, seconds_later, sql
from worker_kit import ONE, STRONG, TWO

from app import health, watch
from app.config import settings

__all__ = ["clean"]


# Settings -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("name", "value", "says"), [
    ("first_pass_per_minute", "fast", "FIRST_PASS_PER_MINUTE must be a whole number; 0 or empty means no limit, not 'fast'"),
    ("first_pass_per_minute", "-1", "FIRST_PASS_PER_MINUTE"), ("preprocess_per_minute", "1.5", "PREPROCESS_PER_MINUTE"),
    ("second_pass_jobs", "0", "SECOND_PASS_JOBS must be a whole number, 1 or more"), ("first_pass_jobs", "", "FIRST_PASS_JOBS"),
    ("ai_requests_per_minute", "openai/gpt-7=5", "not tested: openai/gpt-7"), ("ai_tokens_per_minute", "5,6", "one number"),
    ("ai_tokens_per_minute", f"{ONE}=5,{ONE} =6", "each model once"), ("ai_requests_per_minute", f"{ONE}=many", "'many'"),
    ("ai_tokens_per_minute", "1000", "at least 50000"),
])
def test_a_wrong_setting_is_refused_with_its_name(monkeypatch: pytest.MonkeyPatch, name: str, value: str, says: str) -> None:
    with pytest.raises(ValueError) as e:
        limits(monkeypatch, **{name: value})
    assert says in str(e.value)


def test_one_number_for_all_models_or_one_for_each(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, ai_requests_per_minute=f"50, {STRONG}=5", ai_tokens_per_minute=f"{ONE}=100000", first_pass_per_minute="")
    found = {r["name"]: (r["per_minute"], r["tokens_per_minute"]) for r in sql("SELECT * FROM paces")}
    assert found == {ONE: (50, 100000), TWO: (50, 0), STRONG: (5, 0), "preprocess": (60, 0), "first_pass": (0, 0), "second_pass": (40, 0)}


# Alarms -------------------------------------------------------------------------------------------------------

def test_a_long_queue_at_its_limit_is_no_alarm_but_a_dead_worker_is(monkeypatch: pytest.MonkeyPatch) -> None:
    limits(monkeypatch, first_pass_per_minute="10")
    for _ in range(21):
        add()
    sql("ALTER TABLE procrastinate_events DISABLE TRIGGER USER")
    sql("UPDATE procrastinate_events SET at = at - interval '2 hours'")
    sql("SELECT pace_add('first_pass', date_trunc('second', now()), 7, 0)")
    q = health.status()["queues"][1]
    assert (q["started_last_minute"], q["limit_a_minute"], q["minutes_to_empty"], q["at_its_limit"]) == (7, 10, 3, True)
    assert q["oldest_minutes"] >= 119 and "waiting in first_pass" not in watch.problems(watch.measure(health.status()), set())
    seconds_later(70)
    s = health.status()
    assert s["queues"][1]["minutes_to_empty"] is None and "waiting in first_pass" in watch.problems(watch.measure(s), set())


def test_compose_and_the_example_name_the_same_defaults_as_the_code() -> None:
    compose, example = ((ROOT / f).read_text() for f in ("compose.yaml", ".env.example"))
    names = [n for n in type(settings).model_fields if n.endswith(("_jobs", "_per_minute"))]
    assert len(names) == 8
    for name in names:
        default = type(settings).model_fields[name].default
        assert f"${{{name.upper()}-{default}}}" in compose and f"#{name.upper()}={default}\n" in example
