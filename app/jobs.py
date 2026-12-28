"""The three queues, held in Postgres. People's work is the `tasks` table, not a queue."""
import random
from collections.abc import Iterable
from datetime import datetime, timedelta

from procrastinate import App, BaseRetryStrategy, PsycopgConnector, RetryDecision
from procrastinate.jobs import Job
from procrastinate.manager import JobManager

from app.db import Conn, Row, address, tx

QUEUES = ("preprocess", "first_pass", "second_pass")
OTHER_TASKS = {"officer_remarks": "second_pass"}  # jobs about one form that share a queue: they come LAST
LAST = -10
CHORE = 5  # priority of regular chores: a flood of forms must not hold them up for hours
TRIES = 5  # a worker that dies uses one up too, so a form that kills workers cannot do so for ever


class PutBack(Exception):
    """There is no room at the AI provider now. The job goes back to its place, and no try is counted."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"waits {seconds:.0f} s for its turn")
        self.seconds = seconds


class Retry(BaseRetryStrategy):
    """TRIES in all, with longer and randomised waits so failed jobs do not all return at once."""

    def get_retry_decision(self, *, exception: BaseException, job: Job) -> RetryDecision | None:
        if isinstance(exception, PutBack) and job.id:
            put_back[job.id] = exception.seconds
            return RetryDecision(retry_in={"seconds": 1})  # Paced.retry_job does it our way
        if job.attempts >= TRIES - 1:
            return None
        return RetryDecision(retry_in={"seconds": int(4 ** (job.attempts + 1) * random.uniform(0.5, 1.5))})


class Paced(JobManager):
    """Takes jobs no faster than the limits allow (db/schema/9_pace.sql)."""

    async def fetch_job(self, queues: Iterable[str] | None, worker_id: int) -> Job | None:
        for name in queues or QUEUES:
            row = await self.connector.execute_query_one_async("SELECT (s.job).*, s.held, s.held_at FROM start_job(%(name)s, %(worker)s) s",
                                                               name=name, worker=worker_id)
            if row["id"] is not None:
                for old in [k for k, (_, at) in list(held.items()) if at < row["held_at"] - timedelta(minutes=20)] if row["held_at"] else ():
                    held.pop(old, None)  # an answer was saved already, so no place was needed
                for model, tokens in row["held"].items():
                    held[name, str(row["args"].get("version_id")), model] = tokens, row["held_at"]
                return Job.from_row(row)
        return None

    async def retry_job(self, job: Job, retry_at: datetime | None = None, priority: int | None = None,
                        queue: str | None = None, lock: str | None = None) -> None:
        assert job.id
        if (seconds := put_back.pop(job.id, None)) is None:
            return await super().retry_job(job, retry_at, priority, queue, lock)
        await self.connector.execute_query_async("SELECT put_job_back(%(id)s, %(seconds)s)", id=job.id, seconds=seconds)


put_back: dict[int, float] = {}  # jobs that are ending now: seconds to wait
held: dict[tuple[str, str, str], tuple[float, datetime]] = {}  # queue, version, model: tokens set aside, and in which second
RETRY = Retry()
queue = App(
    connector=PsycopgConnector(conninfo=address()),
    import_paths=["app.workers.preprocess", "app.workers.first_pass", "app.workers.second_pass",
                  "app.workers.officer_remarks", "app.upkeep", "app.snapshots", "app.sampling", "app.recheck"],
)
queue.job_manager = Paced(queue.connector)


def enqueue(c: Conn, name: str, version_id: str, generation: int, priority: int = 0) -> None:
    """Add a job inside the caller's transaction, so the change and its next step happen together or not at all.
    A second identical job waiting in the queue is ignored. A form of a seat that is not open yet gets no job:
    app.waiting.queue_held makes it when the seat opens. Linking a file locks the seat, so one of the two always sees the other."""
    if name not in (*QUEUES, *OTHER_TASKS):
        raise ValueError(name)
    lock = f"{name}:{version_id}:{generation}"
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock,))  # two callers at once: the second sees the job
    c.execute(
        """SELECT procrastinate_defer_jobs_v2(ARRAY[ROW(%s, %s, %s, %s, %s,
             jsonb_build_object('version_id', %s::text, 'generation', %s::int), NULL, NULL)::procrastinate_job_to_defer_v2])
           WHERE NOT EXISTS (SELECT 1 FROM procrastinate_jobs WHERE queueing_lock = %s AND status = 'todo')
             AND NOT seat_is_closed((SELECT form_id FROM form_versions WHERE id = %s))""",
        (OTHER_TASKS.get(name, name), name, priority, lock, lock, version_id, generation, lock, version_id),
    )


def rescue(stale: int, longest: int) -> list[Row]:
    """Take back jobs left running by a worker without a sign of life for `stale` seconds, and jobs older than `longest`,
    whose end could not be recorded. Procrastinate never does this by itself. After the last try a job fails, where
    admins see it. If the same job is waiting already, that one does the work."""
    with tx() as c:
        return c.execute(
            """UPDATE procrastinate_jobs j SET attempts = attempts + 1, scheduled_at = now(), worker_id = NULL,
                 status = (CASE WHEN EXISTS (SELECT 1 FROM procrastinate_jobs o WHERE o.queueing_lock = j.queueing_lock
                             AND o.status = 'todo') THEN 'aborted'
                           WHEN attempts >= %s - 1 THEN 'failed' ELSE 'todo' END)::procrastinate_job_status
               WHERE id IN (SELECT d.id FROM procrastinate_jobs d WHERE d.status = 'doing' AND (
                   NOT EXISTS (SELECT 1 FROM procrastinate_workers w WHERE w.id = d.worker_id
                               AND w.last_heartbeat > now() - make_interval(secs => %s))
                   OR (SELECT max(e.at) FROM procrastinate_events e WHERE e.job_id = d.id AND e.type = 'started')
                      < now() - make_interval(secs => %s))
                 FOR UPDATE SKIP LOCKED)
               RETURNING id, task_name, args, attempts, status::text""", (TRIES, stale, longest)).fetchall()
