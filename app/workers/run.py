"""Run jobs from one or more queues: python -m app.workers.run preprocess
How many at once and how fast is set in .env, see app/workers/pace.py.
SIGTERM or Ctrl-C stops taking new jobs, finishes the ones running, and exits. A second signal stops at once."""
import argparse
import asyncio
import functools
import logging
import os
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
from procrastinate import JobContext
from procrastinate.job_context import AbortReason
from procrastinate.worker import Worker

from app.config import settings
from app.db import pool
from app.jobs import QUEUES, PutBack, queue, rescue
from app.workers import pace
from app.workers.ocr import check_ocr
from app.workers.openrouter import TESTED, TIMEOUT, chosen
from app.workers.spending import never_asked

# Seconds a running job gets to finish. A job makes its AI calls at the same time, and one call can take twice its time
# limit when the answer stalls half way. compose.yaml must allow a little more (stop_grace_period).
GRACE = 2 * TIMEOUT + 30
STALE = GRACE + 60  # without a sign of life for this long, a worker is dead: one that lost the database is gone by then
LIMIT = 900  # a job running for longer than this hangs
EVERY = 30  # between looks for jobs left behind
LOOK = 1  # seconds between looks for a job, because a queue that was full has room again without a sign
log = logging.getLogger("ourtally.workers")


async def limited(stop: asyncio.Event, run: Callable[[], Awaitable[Any]], context: JobContext, worker: Worker) -> Any:
    """A thread cannot be stopped from outside. When a job hangs, the worker takes no more jobs, lets the others finish,
    and ends the whole process; `rescue` then takes the job back. So a job never runs twice at the same time."""
    job, stopping = asyncio.ensure_future(run()), False
    while not (await asyncio.wait({job}, timeout=1))[0]:
        if context.abort_reason() == AbortReason.SHUTDOWN:  # GRACE is over
            log.error("job %s did not finish in time: ending this worker", context.job.id)
            os._exit(1)
        if not stopping and time.time() - context.start_timestamp > LIMIT:
            log.error("job %s hangs: stopping this worker", context.job.id)
            stopping = True
            stop.set()
    return job.result()


async def rescue_often() -> None:
    while True:
        try:
            for job in await asyncio.to_thread(rescue, STALE, LIMIT + STALE):
                log.warning("took back a job left behind: %s", job)
        except psycopg.Error as e:
            log.error("could not look for jobs left behind: %s", e)
        await asyncio.sleep(EVERY)


async def work(jobs: dict[str, int]) -> None:
    """Each queue has its own jobs, so one that is full or slowed down never keeps another waiting."""
    # Our tasks are ordinary functions, so each runs in a thread. The default number of threads depends on the CPUs.
    loop, stop = asyncio.get_running_loop(), asyncio.Event()
    loop.set_default_executor(ThreadPoolExecutor(sum(jobs.values()) + 2))
    for sign in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sign, lambda: os._exit(1) if stop.is_set() else stop.set())
    async with queue.open_async():
        rescuer = asyncio.create_task(rescue_often())
        workers = [asyncio.create_task(queue.run_worker_async(
            queues=[name], concurrency=most, shutdown_graceful_timeout=GRACE, delete_jobs="never", stalled_worker_timeout=STALE,
            worker_middleware=[functools.partial(limited, stop)], install_signal_handlers=False, fetch_job_polling_interval=LOOK,
        )) for name, most in jobs.items()]
        stopped = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait([stopped, *workers], return_when=asyncio.FIRST_COMPLETED)  # one that fails ends them all
            stop.set()
            for w in workers:
                w.cancel()  # takes no more jobs, and waits for its own
            for end in await asyncio.gather(*workers, return_exceptions=True):
                if isinstance(end, Exception):
                    raise end
        finally:
            rescuer.cancel()


def quiet(record: logging.LogRecord) -> bool:
    """A job that waits for its turn is no error: one line, not a page."""
    if record.exc_info and isinstance(record.exc_info[1], PutBack):
        record.exc_info = None
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("queues", nargs="+", choices=QUEUES)
    parser.add_argument("--jobs", type=lambda text: pace.number("--jobs", text, 1), help="at once in each queue, instead of the numbers in .env")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("procrastinate.worker").addFilter(quiet)
    try:
        first, second = chosen(settings.first_pass_models, settings.second_pass_models)
        jobs = pace.save(args.queues, [m.name for m in first], [m.name for m in second], [m.name for m in TESTED])
    except ValueError as e:
        sys.exit(f"Wrong setting in .env: {e}")
    if args.jobs:
        jobs = dict.fromkeys(jobs, args.jobs)
    if "preprocess" not in args.queues:
        for name, models, setting in (("first", first, settings.first_pass_models), ("second", second, settings.second_pass_models)):
            log.info("%s pass models, from %s: %s", name, ".env" if setting.strip() else "the code", ", ".join(m.name for m in models))
        for problem in never_asked(first, second):
            log.warning("this model will never be asked, so forms in doubt go to people: %s", problem)
    try:
        if "preprocess" in args.queues:
            check_ocr()
        asyncio.run(work(jobs))
    finally:
        pool.close()


if __name__ == "__main__":
    main()
