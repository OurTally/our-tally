"""What staff see on the status page."""
import uuid

from health_kit import Hook, calls, clean, hook, job, sql, task, version

from app import health, watch
from app.db import Row, tx

__all__ = ["clean", "hook"]


def test_nothing_wrong(hook: Hook) -> None:
    s = health.status()
    assert health.alive() and s["database"] and s["storage"]
    assert [q["queue"] for q in s["queues"]] == ["preprocess", "first_pass", "second_pass"]
    assert watch.problems(watch.measure(s), set()) == set()
    watch.check()
    assert hook.texts() == []


def test_queues() -> None:
    job(version(), age="45 minutes")
    job(version(), age="5 minutes")
    waits = job(version(), age="50 minutes")  # put off by the reader: not late, but AI reading is on hold
    sql("UPDATE procrastinate_jobs SET scheduled_at = now() + interval '5 minutes' WHERE id = %s", waits)
    failed, again = version(), version()
    for v in (failed, again):
        sql("UPDATE procrastinate_jobs SET status = 'failed' WHERE id = %s", job(v, "second_pass"))
    sql("UPDATE form_versions SET generation = 2 WHERE id = %s", again)  # already being read again: its failure is over
    _, first, second = health.status()["queues"]
    assert {k: first[k] for k in ("queue", "waiting", "running", "put_off", "oldest_minutes", "failed")} == {"queue": "first_pass", "waiting": 3, "running": 0, "put_off": 1, "oldest_minutes": 45, "failed": 0}
    assert (second["failed"], second["oldest_minutes"]) == (1, None)


def test_stuck_forms() -> None:
    lost, no_task, dead = version(), version("needs_people"), version("preprocessed")
    worker = sql("INSERT INTO procrastinate_workers (last_heartbeat) VALUES (now() - interval '1 hour') RETURNING id")
    sql("UPDATE procrastinate_jobs SET status = 'doing', worker_id = %s WHERE id = %s", worker, job(dead))
    busy = version("preprocessed")
    alive = sql("INSERT INTO procrastinate_workers DEFAULT VALUES RETURNING id")
    sql("UPDATE procrastinate_jobs SET status = 'doing', worker_id = %s WHERE id = %s", alive, job(busy))
    version(age="1 minute")
    job(version())
    task(version("needs_people"), "open", "1 hour")
    given_up, rejected = version("escalated"), version("escalated")
    sql("UPDATE form_versions SET failed_reason = 'does not add up' WHERE id = %s", given_up)
    sql("UPDATE form_versions SET failed_reason = 'not usable: blurred' WHERE id = %s", rejected)
    assert health.status()["forms"] == {"stuck": 3, "given_up": 1, "stuck_versions": sorted([lost, no_task, dead])}


def test_people_ai_and_backup() -> None:
    v = version("needs_people")
    task(v, "open", "13 hours")
    task(version("needs_people"), "reviewer", "25 hours")
    calls(good=15, bad=5, usd=0.5)
    sql("INSERT INTO costs (pass, model, billed_to, ok, usd, at) VALUES ('p', 'm', 'b', false, 99, now() - interval '24 hours')")
    sql("INSERT INTO costs (pass, model, billed_to, ok) VALUES ('p', 'm', 'unknown', false)")  # still waiting for its answer
    sql("UPDATE settings SET value = '12' WHERE key = 'ai_daily_limit_usd'")
    sql("INSERT INTO settings (key, value) VALUES ('last_backup', to_jsonb(now() - interval '27 hours'))")
    s = health.status()
    assert s["people"] == {"tasks": 1, "oldest_task_minutes": 780, "reviewer_cases": 1, "oldest_case_minutes": 1500}
    assert s["ai"] == {"on_hold": None, "usd_today": 10, "usd_limit": 12, "calls_last_hour": 20, "failed_last_hour": 5}
    assert s["backup"] == {"last_backup_minutes": 1620}
    assert watch.problems(watch.measure(s), set()) == {
        "work for people", "reviewer cases", "AI failures", "AI spending", "backup"}


def scraper() -> Row | None:
    """What the status says when the last upload was three hours ago. Real uploads can never be deleted, so a temporary
    table takes their place, and other tests do not matter."""
    with tx() as c:
        c.execute("CREATE TEMP TABLE sightings ON COMMIT DROP AS SELECT now() - interval '3 hours' AS seen_at")
        return c.execute(health.SCRAPER).fetchone()


def test_scraper_silence_matters_only_after_voting() -> None:
    assert scraper() == {"last_upload_minutes": 180, "quiet_minutes": 0}
    sql("INSERT INTO elections (id, name, held_on, status) VALUES (%s, 'x', (now() AT TIME ZONE 'Africa/Nairobi')::date - 2, 'open')",
        f"t-{uuid.uuid4().hex[:8]}")
    assert scraper() == {"last_upload_minutes": 180, "quiet_minutes": 180}
    sql("UPDATE settings SET value = 'false' WHERE key = 'uploads_on'")
    try:
        assert scraper() == {"last_upload_minutes": 180, "quiet_minutes": 0}
    finally:
        sql("UPDATE settings SET value = 'true' WHERE key = 'uploads_on'")


def test_a_ward_form_that_was_read_is_done_and_remarks_that_wait_are_no_trouble() -> None:
    read = version("preprocessed")
    sql("INSERT INTO derived_rows (version_id, row_code, cells) VALUES (%s, 'total', %s)", read,
        '{"valid": {"as_written": "5", "value": 5, "mark": "written"}}')
    sql("UPDATE procrastinate_jobs SET task_name = 'officer_remarks' WHERE id = %s", job(version("preprocessed"), "second_pass", "3 hours"))
    found = health.status()
    assert found["forms"]["stuck"] == 0 and found["queues"][2]["oldest_minutes"] is None
