"""The worker as a real process."""
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable

from worker_kit import (
    Place,
    jobs,
    state,
)

from app.db import tx
from app.jobs import enqueue
from app.workers import openrouter, run


def wait_for(check: Callable[[], bool], seconds: int = 30) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.2)
    return False


def test_the_worker_runs_jobs_and_stops_cleanly() -> None:
    place = Place(["Ann One"])
    with tx() as c:  # a closed election is still published once more, and hundreds would keep the only place busy
        c.execute("UPDATE elections SET status = 'draft' WHERE id <> %s", (place.election,))
        c.execute("UPDATE procrastinate_jobs SET status = 'cancelled' WHERE status = 'todo'")
    version = place.version(data=b"\xff\xd8\xff" + uuid.uuid4().bytes)
    with tx() as c:
        enqueue(c, "preprocess", version, 1)
    worker = subprocess.Popen([sys.executable, "-m", "app.workers.run", "preprocess", "--jobs", "1"])
    try:
        assert wait_for(lambda: state(version)[0] == "needs_people")
        assert wait_for(lambda: jobs(version, "preprocess")[0]["status"] == "succeeded")
        worker.send_signal(signal.SIGTERM)
        assert worker.wait(20) == 0
    finally:
        worker.kill()


def test_the_worker_waits_for_the_longest_call() -> None:
    assert run.GRACE > 2 * openrouter.TIMEOUT
