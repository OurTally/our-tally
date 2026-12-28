"""The three queues, held in Postgres. People's work is the `tasks` table, not a queue."""
from procrastinate import App, PsycopgConnector, RetryStrategy

from app.config import settings
from app.db import Conn

QUEUES = ("preprocess", "first_pass", "second_pass")
RETRY = RetryStrategy(max_attempts=5, exponential_wait=4)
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
    c.execute(
        """SELECT procrastinate_defer_jobs_v2(ARRAY[ROW(%s, %s, %s, %s, %s,
             jsonb_build_object('version_id', %s::text, 'generation', %s::int), NULL, NULL)::procrastinate_job_to_defer_v2])
           WHERE NOT EXISTS (SELECT 1 FROM procrastinate_jobs WHERE queueing_lock = %s AND status = 'todo')""",
        (name, name, priority, lock, lock, version_id, generation, lock),
    )
