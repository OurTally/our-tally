"""What the tests of the status page and the alerts share. The webhook is faked; the database and storage are real."""
import json
import socket
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app import health, watch
from app.db import Row, tx
from app.jobs import enqueue

SECRET = "token-in-the-address"
HOOK = f"https://hooks.example.com/{SECRET}"


def sql(text: str, *args: object) -> Any:
    """Run one statement. Returns the first value of the first row, if there is one."""
    with tx() as c:
        done = c.execute(text, args)
        row = done.fetchone() if done.description else None
    return next(iter(row.values())) if row else None


def version(status: str = "received", age: str = "1 hour") -> str:
    return str(sql("""INSERT INTO form_versions (sha256, storage_key, media_type, bytes, source_url, fetched_at, votes_status,
        created_at) VALUES (%s, 'k', 'image/jpeg', 1, 'u', now(), %s, now() - %s::interval) RETURNING id""",
        uuid.uuid4().hex * 2, status, age))


def job(version_id: str, name: str = "first_pass", age: str = "0 minutes") -> int:
    with tx() as c:
        enqueue(c, name, version_id, 1)
    number = sql("SELECT id FROM procrastinate_jobs WHERE args->>'version_id' = %s ORDER BY id DESC LIMIT 1", version_id)
    sql("UPDATE procrastinate_events SET at = at - %s::interval WHERE job_id = %s", age, number)
    return int(number)


def task(version_id: str, state: str, age: str) -> None:
    sql("""INSERT INTO tasks (version_id, kind, field, reason, priority, answers_needed, max_answers, state, created_at)
        VALUES (%s, 'number', 'total', 'doubt', 1, 3, 9, %s, now() - %s::interval)""", version_id, state, age)


def calls(good: int, bad: int, usd: float = 0) -> None:
    sql("""INSERT INTO costs (pass, model, billed_to, ok, usd, at) SELECT 'first_pass', 'm', 'b', n > %s, %s, now() - interval '3 minutes'
        FROM generate_series(1, %s) n""", bad, usd, good + bad)


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    """Every test starts with nothing wrong. Files cannot be deleted, so old ones are marked as not usable."""
    with tx() as c:
        c.execute("UPDATE form_versions SET failed_reason = 'not usable: from an earlier test'")
        c.execute("DELETE FROM procrastinate_jobs")
        c.execute("UPDATE tasks SET state = 'cancelled' WHERE state IN ('open', 'reviewer')")
        c.execute("DELETE FROM costs")
        c.execute("DELETE FROM settings WHERE key IN ('last_backup', 'ai_paused')")
        limit = c.execute("SELECT value FROM settings WHERE key = 'ai_daily_limit_usd'").fetchone()
        c.execute("UPDATE settings SET value = '5' WHERE key = 'ai_daily_limit_usd'")
        c.execute("UPDATE elections SET status = 'closed'")
    yield
    assert limit
    sql("UPDATE settings SET value = %s WHERE key = 'ai_daily_limit_usd'", Jsonb(limit["value"]))


class Hook:
    """Stands in for the webhook, and for looking up its address."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.answer: Any = httpx.Response(200)
        self.addresses = ["93.184.216.34"]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        assert isinstance(self.answer, httpx.Response)
        return self.answer

    def texts(self) -> list[str]:
        """What was sent since the last time we asked."""
        found, self.asked = [json.loads(r.content)["text"] for r in self.asked], []
        return found


@pytest.fixture
def hook(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Hook]:
    fake, real = Hook(), socket.getaddrinfo

    def look_up(host: Any, *args: Any, **more: Any) -> Any:
        if host != "hooks.example.com":
            return real(host, *args, **more)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in fake.addresses]

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    monkeypatch.setattr(watch, "client", httpx.Client(transport=httpx.MockTransport(fake)))
    monkeypatch.setenv("ALERT_WEBHOOK", HOOK)
    monkeypatch.setenv("WATCH_STATE", str(tmp_path / "watch.json"))
    yield fake


def no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    dead: ConnectionPool[psycopg.Connection[Row]] = ConnectionPool(
        "postgresql://x:x@127.0.0.1:1/x", min_size=0, max_size=1, open=False, kwargs={"row_factory": dict_row})
    monkeypatch.setattr(health, "pool", dead)
