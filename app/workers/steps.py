"""Running a step that pays for AI, and stopping all of them while that is not possible."""
import logging
import random
from collections.abc import Callable
from typing import Any

from procrastinate import JobContext

from app.db import Conn, tx
from app.jobs import LAST, RETRY, PutBack, enqueue
from app.workers.openrouter import Paused, TryAgain
from app.workers.pace import NoRoom

log = logging.getLogger("ourtally.workers")


class NotNow(Paused):
    """Already paused, or switched off by staff."""


def setting(c: Conn, key: str, default: Any) -> Any:
    row = c.execute("SELECT value FROM settings WHERE key = %s", (key,)).fetchone()
    return default if row is None else row["value"]


def why_paused(c: Conn) -> str | None:
    if setting(c, "model_calls_on", False) is not True:
        return "AI calls are switched off"
    row = c.execute("SELECT value->>'why' AS why FROM settings WHERE key = 'ai_paused' AND (value->>'until')::timestamptz > now()")
    found = row.fetchone()
    return str(found["why"]) if found else None


def pause(why: str) -> None:
    """Stop all AI calls for a quarter of an hour and tell staff, who see `ai_paused` with the other settings."""
    log.error("ALERT: AI calls are paused: %s", why)
    with tx() as c:
        c.execute(
            """INSERT INTO settings (key, value)
               VALUES ('ai_paused', jsonb_build_object('why', %s::text, 'until', now() + interval '15 minutes'))
               ON CONFLICT (key) DO UPDATE SET value = excluded.value, changed_at = now()""", (why,))


def later(name: str, version_id: str, generation: int) -> None:
    """Put the job back for a while, without using up one of its tries. The records of its earlier waits are removed, so
    that they do not pile up during a long pause."""
    with tx() as c:
        c.execute("DELETE FROM procrastinate_jobs WHERE queueing_lock = %s AND status = 'succeeded'",
                  (f"{name}:{version_id}:{generation}",))
        enqueue(c, name, version_id, generation, priority={"second_pass": 10, "officer_remarks": LAST}.get(name, 0))
        c.execute(
            """UPDATE procrastinate_jobs SET scheduled_at = now() + make_interval(secs => %s)
               WHERE queueing_lock = %s AND status = 'todo'""",
            (random.uniform(300, 900), f"{name}:{version_id}:{generation}"),
        )


def run_step(name: str, context: JobContext, version_id: str, generation: int, step: Callable[[str, int], None]) -> None:
    """Run a step that pays for AI. While AI calls are not possible the job waits: an outage is never the form's fault."""
    with tx() as c:
        waiting = why_paused(c)
    if waiting:
        return later(name, version_id, generation)
    try:
        step(version_id, generation)
    except Paused as e:
        if not isinstance(e, NotNow) and name != "officer_remarks":  # trouble with the remarks never stops the votes
            pause(str(e))
        later(name, version_id, generation)
    except NoRoom as e:
        raise PutBack(e.seconds) from None
    except TryAgain as e:
        if RETRY.get_retry_decision(exception=e, job=context.job) is not None:
            raise
        later(name, version_id, generation)
