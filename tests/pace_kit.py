"""Limits for the tests of the pace, and a clock that can be moved on."""
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from worker_kit import ONE, STRONG, TWO

from app.config import settings
from app.db import Row, tx
from app.jobs import held
from app.workers import pace
from app.workers.openrouter import TryAgain

TESTED = [ONE, TWO, STRONG]


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    with tx() as c:  # what other tests left waiting
        c.execute("UPDATE procrastinate_jobs SET status = 'cancelled' WHERE status = 'todo'")
    yield
    held.clear()
    with tx() as c:
        c.execute("DELETE FROM pace_use")
        c.execute("DELETE FROM paces")
        c.execute("UPDATE procrastinate_jobs SET status = 'cancelled' WHERE status = 'todo'")


def limits(monkeypatch: pytest.MonkeyPatch, **values: str) -> dict[str, int]:
    for name, value in values.items():
        monkeypatch.setattr(settings, name, value)
    return pace.save(["preprocess", "first_pass", "second_pass"], [ONE, TWO], [STRONG], TESTED)


def sql(text: str, *args: object) -> list[Row]:
    with tx() as c:
        done = c.execute(text, args)
        return done.fetchall() if done.description else []


def start(queue: str = "first_pass") -> Row:
    return sql("SELECT (s.job).id, s.held FROM start_job(%s, NULL) s", queue)[0]


def seconds_later(n: float) -> None:
    """The clock cannot be moved, so everything that happened moves back."""
    for r in sql("DELETE FROM pace_use RETURNING *"):
        sql("INSERT INTO pace_use VALUES (%s, %s::timestamptz - make_interval(secs => %s), %s, %s)", r["name"], r["second"], n, r["uses"], r["tokens"])
    sql("UPDATE paces SET slow_until = slow_until - make_interval(secs => %s), cut_at = cut_at - make_interval(secs => %s), "
        "trouble_at = trouble_at - make_interval(secs => %s)", n, n, n)


def slow(sent_ago: float = 0, code: int = 429, wait: str = "", version: str = "v") -> float | None:
    error = TryAgain("busy")
    error.code, error.wait = code, wait
    try:
        pace.slow_down(ONE, version, datetime.now(UTC) - timedelta(seconds=sent_ago), error)
    except pace.NoRoom as e:
        return e.seconds
    return None


def speed() -> int:
    return int(sql("SELECT floor(pace_now(p, now())) AS n FROM paces p WHERE name = %s", ONE)[0]["n"])


