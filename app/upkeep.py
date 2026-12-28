"""Regular chores, run by the workers that already exist. Procrastinate starts each one once, however many workers run."""
import logging
import time

from app import known, sessions, suspend, tasks
from app.db import tx
from app.jobs import CHORE, queue

log = logging.getLogger("ourtally.upkeep")
KNOWN_ITEMS = 1000
FINISHED_JOBS = """DELETE FROM procrastinate_jobs j WHERE status IN ('succeeded', 'cancelled', 'aborted')
  AND NOT EXISTS (SELECT 1 FROM procrastinate_events e WHERE e.job_id = j.id AND e.at > now() - %s::interval)"""


@queue.periodic(cron="17 * * * *", periodic_id="known_items")
@queue.task(name="known_items", priority=CHORE, queue="preprocess", queueing_lock="known_items")
def known_items(timestamp: int) -> None:
    with tx() as c:
        retired, added = known.make_known_items(c, KNOWN_ITEMS)
    log.info("known items: %s added, %s retired", added, retired)


@queue.periodic(cron="47 * * * *", periodic_id="stuck_tasks")
@queue.task(name="stuck_tasks", priority=CHORE, queue="preprocess", queueing_lock="stuck_tasks")
def stuck_tasks(timestamp: int) -> None:
    """Tasks that nobody who is here can add an answer to go to a reviewer, so none hangs for ever."""
    with tx() as c:
        found = tasks.stuck(c)
    for task_id in found:
        with tx() as c:  # one at a time, so no locks are held for long
            tasks.pass_on(c, task_id)
    log.info("%s stuck tasks found", len(found))


@queue.periodic(cron="* * * * *", periodic_id="check_again")
@queue.task(name="check_again", priority=CHORE, queue="preprocess", queueing_lock="check_again")
def check_again(timestamp: int) -> None:
    """Numbers that rest on the answers of volunteers we no longer trust are asked again."""
    end = time.monotonic() + 30  # the next run goes on where this one ends
    while time.monotonic() < end:
        with tx() as c:
            if not suspend.check_next(c):
                return


@queue.periodic(cron="40 0 * * *", periodic_id="forget_visits")  # 03:40 in Nairobi
@queue.task(name="forget_visits", priority=CHORE, queue="preprocess", queueing_lock="forget_visits")
def forget_visits(timestamp: int) -> None:
    """Delete visit records after 90 days. Their answers stay, but no longer count on tasks that are still open.
    Records of finished jobs go too; failed ones stay for an admin."""
    with tx() as c:
        dropped = tasks.discount_old_visits(c, sessions.KEEP)
        c.execute("""UPDATE claims SET network_sha = NULL WHERE session_id IN
                     (SELECT id FROM helper_sessions WHERE last_seen_at < now() - %s::interval)""", (sessions.KEEP,))
        sessions.forget_old(c)
        c.execute(FINISHED_JOBS, (sessions.KEEP,))
    log.info("old visits deleted; %s answers on open tasks no longer count", dropped)
