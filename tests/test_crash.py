"""Workers that die, hang or lose the database. Real worker processes and the real queue; only the work inside a job, or
the AI provider, is made up. The waiting times are shortened, their order is kept."""
import os
import signal
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from crash_kit import Workers, add, ended, job, noted, ready, wait, workers
from test_settle import GOOD

from app.db import tx
from app.jobs import enqueue
from app.routes.admin import OVERVIEW

__all__ = ["workers"]

BASE, _, NAME = os.environ["DATABASE_URL"].rpartition("/")


def test_a_job_of_a_killed_worker_runs_again(workers: Workers) -> None:
    version = add()
    first = workers.start("hang")
    wait(lambda: noted(version))
    first.send_signal(signal.SIGKILL)
    first.wait()
    assert job(version)["status"] == "doing"
    workers.start("0")
    wait(ended(version))
    assert noted(version) == ["start", "start", "end"] and job(version)["attempts"] == 2


def test_a_stopping_worker_finishes_its_job(workers: Workers) -> None:
    version, waiting = add(), add()
    worker = workers.start("1.5")
    wait(lambda: noted(version))
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(10) == 0
    assert noted(version) == ["start", "end"] and job(version)["status"] == "succeeded"
    assert noted(waiting) == [] and job(waiting)["status"] == "todo"


def test_a_worker_survives_losing_its_connections(workers: Workers) -> None:
    version = add()
    worker = workers.start("1.5")
    wait(lambda: noted(version))
    with tx() as c:
        cut = c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = %s", (worker.args,)).fetchall()
    assert len(cut) >= 2
    wait(ended(version))
    after = add()
    wait(ended(after))
    assert worker.poll() is None and noted(version) == noted(after) == ["start", "end"]


def test_a_finished_job_that_could_not_be_recorded_is_found(workers: Workers) -> None:
    """The database is away when the job ends. Its worker stops, and another takes the job back, never at the same time."""
    version = add()
    first = workers.start("0.7")
    wait(lambda: noted(version))
    with psycopg.connect(f"{BASE}/postgres", autocommit=True) as c:  # only our own database, and only its workers
        c.execute(f'ALTER DATABASE "{NAME}" ALLOW_CONNECTIONS false')
        try:
            c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND application_name = %s",
                      (NAME, first.args))
            first.wait(20)
        finally:
            c.execute(f'ALTER DATABASE "{NAME}" ALLOW_CONNECTIONS true')
    assert "work done" in workers.log(first) and job(version)["status"] == "doing"
    workers.start("0")
    wait(ended(version))
    assert noted(version) == ["start", "start", "end"]


def test_a_finished_job_is_found_although_its_worker_lives(workers: Workers) -> None:
    version = add()
    worker = workers.start("unrecorded")
    wait(ended(version))
    assert worker.poll() is None and noted(version) == ["start", "end"] * 2 and job(version)["attempts"] == 2


def test_two_workers_never_share_a_job(workers: Workers) -> None:
    versions = [f"made-up-{uuid.uuid4().hex}" for _ in range(20)]
    with ThreadPoolExecutor(8) as threads:
        list(threads.map(add, versions * 3))  # asked for three times at once
    hold = "UPDATE procrastinate_jobs SET scheduled_at = now() + %s * interval '1 hour' WHERE status = 'todo'"
    with tx() as c:
        c.execute(hold, (1,))
    pair = [workers.start("both", jobs=2) for _ in range(2)]
    wait(lambda: all("Starting worker" in workers.log(p) for p in pair))
    with tx() as c:
        c.execute(hold, (0,))
    wait(lambda: all(ended(v)() for v in versions), 60)
    assert all(noted(v) == ["start", "end"] for v in versions)
    with tx() as c:
        used = c.execute("SELECT DISTINCT pid FROM crash_log WHERE version_id = ANY(%s)", (versions,)).fetchall()
    assert {r["pid"] for r in used} == {p.pid for p in pair}


@pytest.mark.parametrize("mode", ["fail", "kill"])
def test_a_job_that_never_works_ends_with_the_admins(workers: Workers, mode: str) -> None:
    version = ready()
    tries = 5
    if mode == "kill":  # a killed worker uses up one try, as the first test shows, so begin at the last
        tries = 1
        with tx() as c:
            c.execute("UPDATE procrastinate_jobs SET attempts = 4 WHERE id = %s", (job(version)["id"],))
        assert workers.start("kill").wait(20) == -signal.SIGKILL
    workers.start("0" if mode == "kill" else mode)
    wait(ended(version, "failed"))
    assert noted(version) == ["start"] * tries and job(version)["attempts"] == 5
    with tx() as c:
        assert version in {r["version_id"] for r in c.execute(OVERVIEW["failed_jobs"])}


def test_a_hanging_job_ends_its_worker_and_runs_again(workers: Workers) -> None:
    version = add()
    first = workers.start("hang")
    wait(lambda: noted(version))
    workers.start("0")
    assert first.wait(20) == 1
    assert job(version)["status"] == "doing" and noted(version) == ["start"]  # not taken while the first one lived
    wait(ended(version))
    assert noted(version) == ["start", "start", "end"]


def test_a_job_already_waiting_again_replaces_the_dead_one(workers: Workers) -> None:
    version = add()
    first = workers.start("hang")
    wait(lambda: noted(version))
    with tx() as c:
        enqueue(c, "first_pass", version, 1)  # as a step does when the form must be read once more
    first.kill()
    workers.start("0")
    with tx() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM procrastinate_jobs WHERE args->>'version_id' = %s ORDER BY id", (version,))]

    def statuses() -> list[str]:
        with tx() as c:
            return [r["s"] for r in c.execute("SELECT status::text AS s FROM procrastinate_jobs WHERE id = ANY(%s) ORDER BY id", (ids,))]

    wait(lambda: statuses() == ["aborted", "succeeded"])
    assert noted(version) == ["start", "start", "end"]


@pytest.mark.parametrize(("mode", "calls"), [("asking", 4), ("saved", 2), ("settled", 2)])
def test_nothing_is_settled_twice_and_no_saved_answer_is_bought_again(workers: Workers, mode: str, calls: int) -> None:
    """Only answers that were still on their way when the worker died are asked for again, and those are in `costs` too."""
    version = ready()
    assert workers.start(mode, asked=version).wait(20) == -signal.SIGKILL
    assert job(version)["status"] == "doing" and len(noted(version)) == 2
    workers.start("real", asked=version)
    wait(ended(version))
    assert len(noted(version)) == calls
    with tx() as c:
        def count(sql: str) -> int:
            return len(c.execute(sql, (version,)).fetchall())

        assert count("SELECT 1 FROM costs WHERE version_id = %s") == calls
        assert count("SELECT 1 FROM form_versions WHERE id = %s AND votes_status = 'ai_agreed'") == 1
        assert count("SELECT 1 FROM field_results WHERE version_id = %s") == len(GOOD)
        assert count("SELECT 1 FROM audit_log WHERE action = 'settled' AND detail->>'version_id' = %s") == 1
