"""The three queues, held in Postgres. People's work is the `tasks` table, not a queue."""
import random

from procrastinate import App, BaseRetryStrategy, PsycopgConnector, RetryDecision
from procrastinate.jobs import Job

from app.config import settings
from app.db import Conn

QUEUES = ("preprocess", "first_pass", "second_pass")


class Retry(BaseRetryStrategy):
    """Five tries in all, with longer and randomised waits so failed jobs do not all return at once."""

    def get_retry_decision(self, *, exception: BaseException, job: Job) -> RetryDecision | None:
        if job.attempts >= 4:
            return None
        return RetryDecision(retry_in={"seconds": int(4 ** (job.attempts + 1) * random.uniform(0.5, 1.5))})


RETRY = Retry()
queue = App(
    connector=PsycopgConnector(conninfo=settings.database_url),
    import_paths=["app.workers.preprocess", "app.workers.first_pass", "app.workers.second_pass"],
)


def enqueue(c: Conn, name: str, version_id: str, generation: int, priority: int = 0) -> None:
    """Add a job inside the caller's transaction, so the change and its next step happen together or not at all.
    A second identical job waiting in the queue is ignored."""
    if name not in QUEUES:
        raise ValueError(name)
    lock = f"{name}:{version_id}:{generation}"
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock,))  # two callers at once: the second sees the job
    c.execute(
        """SELECT procrastinate_defer_jobs_v2(ARRAY[ROW(%s, %s, %s, %s, %s,
             jsonb_build_object('version_id', %s::text, 'generation', %s::int), NULL, NULL)::procrastinate_job_to_defer_v2])
           WHERE NOT EXISTS (SELECT 1 FROM procrastinate_jobs WHERE queueing_lock = %s AND status = 'todo')""",
        (name, name, priority, lock, lock, version_id, generation, lock),
    )
