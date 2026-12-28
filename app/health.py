"""Is everything working? `alive` is for the public address that uptime checks ask; `status` is for staff and app/watch.py.
Ages are in whole minutes. Nothing here says anything about a helper, or shows a number from a form."""
import logging

import boto3
import psycopg
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import settings
from app.db import Row, pool
from app.jobs import QUEUES
from app.pace_status import add_pace
from app.settle import NOT_USABLE
from app.waiting import NOT_OPEN

log = logging.getLogger("ourtally.health")


def minutes(since: str) -> str:
    """SQL: whole minutes from this moment until now."""
    return f"floor(extract(epoch FROM now() - {since}) / 60)::int"


# `put_off`: AI reading puts a job back for later, without counting a try, while AI calls are not possible. A short wait
# for its turn at the provider is not that. The officers' remarks wait on purpose until no votes do.
# Failed jobs count only while they still matter: for a form's current file and run, or a regular chore since yesterday.
QUEUE = f"""
  WITH jobs AS (
    SELECT j.*, greatest(j.scheduled_at, e.at) AS ready_at, j.scheduled_at > e.at + interval '2 minutes'
        AND j.task_name <> 'officer_remarks' AS later
    FROM procrastinate_jobs j LEFT JOIN LATERAL (SELECT max(at) AS at FROM procrastinate_events WHERE job_id = j.id
        AND type IN ('deferred', 'deferred_for_retry', 'retried')) e ON true WHERE j.status IN ('todo', 'doing'))
  SELECT q.name AS queue,
    count(j.id) FILTER (WHERE j.status = 'todo') AS waiting,
    count(j.id) FILTER (WHERE j.status = 'doing') AS running,
    count(j.id) FILTER (WHERE j.attempts = 0 AND j.later) AS put_off,
    {minutes("min(j.ready_at) FILTER (WHERE j.status = 'todo' AND j.ready_at <= now() AND j.task_name <> 'officer_remarks')")} AS oldest_minutes,
    (SELECT count(*) FROM procrastinate_jobs x LEFT JOIN form_versions v ON v.id = x.args->>'version_id'
       LEFT JOIN forms f ON f.id = v.form_id
     WHERE x.status = 'failed' AND x.queue_name = q.name AND CASE WHEN x.args ? 'version_id'
       THEN v.generation = (x.args->>'generation')::int AND (v.form_id IS NULL OR f.current_version_id = v.id)
       ELSE EXISTS (SELECT 1 FROM procrastinate_events e WHERE e.job_id = x.id AND e.type = 'failed'
                    AND e.at > now() - interval '1 day') END) AS failed
  FROM unnest(%s::text[]) WITH ORDINALITY q(name, place) LEFT JOIN jobs j ON j.queue_name = q.name
  GROUP BY q.name, q.place ORDER BY q.place"""

# Stuck: a form that is not finished, with nothing left that would move it on. A job whose worker died does not count.
# Forms the AI gave up on, and failed jobs, are counted on their own.
STUCK = f"""
  WITH unfinished AS (SELECT v.id, v.votes_status, v.failed_reason, v.failed_reason IS NULL AND NOT CASE
      WHEN v.votes_status IN ('needs_people', 'under_review')
      THEN v.id IN (SELECT version_id FROM tasks WHERE state IN ('open', 'reviewer') AND reason <> 'known')
      ELSE (v.id, v.generation) IN (SELECT j.args->>'version_id', (j.args->>'generation')::int
        FROM procrastinate_jobs j LEFT JOIN procrastinate_workers w ON w.id = j.worker_id
        WHERE j.args ? 'version_id' AND (j.status IN ('todo', 'failed')
          OR j.status = 'doing' AND w.last_heartbeat > now() - interval '10 minutes')) END AS stuck
    FROM form_versions v LEFT JOIN forms f ON f.id = v.form_id
    WHERE v.votes_status NOT IN ('ai_agreed', 'people_confirmed') AND v.created_at < now() - interval '10 minutes'
      AND (v.form_id IS NULL OR f.current_version_id = v.id) AND NOT starts_with(coalesce(v.failed_reason, ''), %s)
      AND NOT EXISTS (SELECT 1 FROM derived_rows d WHERE d.version_id = v.id)  -- a ward or constituency form that was read is done
      AND NOT ({NOT_OPEN}))  -- those wait on purpose
  SELECT count(*) FILTER (WHERE stuck) AS stuck, count(*) FILTER (WHERE failed_reason IS NOT NULL
      AND votes_status IN ('received', 'preprocessed', 'escalated')) AS given_up,
    coalesce((array_agg(id ORDER BY id) FILTER (WHERE stuck))[1:20], '{{}}') AS stuck_versions FROM unfinished"""

# `quiet_minutes` counts only while results are expected: from 18:00 on election day, for a week. Otherwise it is 0.
SCRAPER = f"""
  WITH last AS (SELECT max(seen_at) AS at FROM sightings),
    voting AS (SELECT max((held_on + time '18:00') AT TIME ZONE 'Africa/Nairobi') AS closed FROM elections
      WHERE status = 'open' AND (SELECT value FROM settings WHERE key = 'uploads_on') = 'true'
        AND now() AT TIME ZONE 'Africa/Nairobi' BETWEEN held_on + time '18:00' AND held_on + 7 + time '18:00')
  SELECT {minutes("last.at")} AS last_upload_minutes,
    CASE WHEN closed IS NULL THEN 0 ELSE {minutes("greatest(last.at, closed)")} END AS quiet_minutes FROM last, voting"""

PEOPLE = f"""
  SELECT count(*) FILTER (WHERE state = 'open') AS tasks,
    {minutes("min(created_at) FILTER (WHERE state = 'open')")} AS oldest_task_minutes,
    count(*) FILTER (WHERE state = 'reviewer') AS reviewer_cases,
    {minutes("min(created_at) FILTER (WHERE state = 'reviewer')")} AS oldest_case_minutes
  FROM tasks WHERE state IN ('open', 'reviewer') AND reason <> 'known'"""

# Few trusted helpers while work waits, or many new ones at once: then a small group could outvote the others.
HELPERS = """
  SELECT (SELECT count(DISTINCT s.network_sha) FROM helper_sessions s JOIN helpers h ON h.id = s.helper_id
      WHERE s.last_seen_at > now() - interval '1 hour' AND h.trusted AND NOT h.suspended) AS networks_last_hour,
    count(*) FILTER (WHERE created_at > now() - interval '1 hour') AS new_last_hour,
    round(count(*) / 24.0, 1)::float AS new_an_hour_today
  FROM helpers WHERE created_at > now() - interval '24 hours'"""

# A call is saved as failed until its answer is in, so the last two minutes say nothing about failures yet.
AI = """
  SELECT (SELECT CASE WHEN bool_or(key = 'model_calls_on' AND value <> 'true') THEN 'AI calls are switched off'
      ELSE max(value->>'why') FILTER (WHERE key = 'ai_paused' AND (value->>'until')::timestamptz > now()) END FROM settings) AS on_hold,
    coalesce(sum(usd) FILTER (WHERE at >= date_trunc('day', now(), 'Africa/Nairobi')), 0)::float AS usd_today,
    (SELECT (value #>> '{}')::float FROM settings WHERE key = 'ai_daily_limit_usd') AS usd_limit,
    count(*) FILTER (WHERE at BETWEEN now() - interval '62 minutes' AND now() - interval '2 minutes') AS calls_last_hour,
    count(*) FILTER (WHERE at BETWEEN now() - interval '62 minutes' AND now() - interval '2 minutes' AND NOT ok) AS failed_last_hour
  FROM costs WHERE at > now() - interval '25 hours'"""

BACKUP = f"""SELECT {minutes("max((value #>> '{}')::timestamptz)")} AS last_backup_minutes
  FROM settings WHERE key = 'last_backup'"""


def alive() -> bool:
    """Cheap enough for anyone to ask: can we reach the database?"""
    try:
        pool.open()
        with pool.connection(timeout=5) as c:
            c.execute("SELECT 1")
    except psycopg.Error:
        return False
    return True


def storage_works() -> bool:
    # Its own client: the shared one waits minutes before it gives up.
    quick = Config(s3={"addressing_style": "path"}, connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1})
    try:
        boto3.client("s3", endpoint_url=settings.s3_endpoint, region_name=settings.s3_region, config=quick,
                     aws_access_key_id=settings.s3_access_key, aws_secret_access_key=settings.s3_secret_key,
                     ).head_bucket(Bucket=settings.s3_bucket)
    except (BotoCoreError, ClientError) as e:
        log.error("storage check failed: %s", type(e).__name__)
        return False
    return True


def status() -> Row:
    """Everything staff need to see at once. Only `database` and `storage` are there when the database does not answer."""
    found: Row = {"database": True, "storage": storage_works()}
    try:
        pool.open()
        with pool.connection(timeout=5) as c:
            c.execute("SET LOCAL statement_timeout = '10s'")
            found["queues"] = c.execute(QUEUE, (list(QUEUES),)).fetchall()
            found["ai_models"] = add_pace(c, found["queues"])
            found["forms"] = c.execute(STUCK, (NOT_USABLE,)).fetchone()
            never = c.execute("SELECT value FROM settings WHERE key = 'ai_never_asked'").fetchone()
            found["ai_never_asked"] = never["value"] if never else []  # as the worker found when it started
            for name, sql in (("scraper", SCRAPER), ("people", PEOPLE), ("helpers", HELPERS), ("ai", AI), ("backup", BACKUP)):
                found[name] = c.execute(sql).fetchone()
    except psycopg.Error as e:
        log.error("database check failed: %s: %s", type(e).__name__, e)
        return {"database": False, "storage": found["storage"]}
    return found
