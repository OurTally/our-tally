"""Real workers in their own processes, with made-up steps and answers, for tests that kill them."""
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb
from test_settle import GOOD, Place

from app import settle, storage
from app.db import Row, tx
from app.jobs import enqueue
from app.workers import images

ANSWER = {f: str(x) for f, x in GOOD.items()}
ROOT = Path(__file__).resolve().parents[1]
WORKER = f"""
import functools, json, os, random, sys, threading, time
import httpx
from app import db, jobs
from app.workers import first_pass, openrouter, run

mode = sys.argv.pop(1)
run.LIMIT, run.GRACE, run.STALE = (60, 60, 120) if mode == "both" else (2, 2, 4)
run.LOOK = 0.2
run.EVERY = 60 if mode == "1.5" else 0.2  # there, it must not be the one that meets the dead connection
random.uniform = lambda a, b: 0  # no waiting between tries
if mode == "0.7":  # the test in which the database is away
    db.pool.timeout = jobs.queue.connector._pool_args["timeout"] = 1
jobs.queue.run_worker_async = functools.partial(jobs.queue.run_worker_async, update_heartbeat_interval=0.3)

def note(version, what):
    with db.tx() as c:
        c.execute("INSERT INTO crash_log (version_id, pid, what) VALUES (%s, %s, %s)", (version, os.getpid(), what))

def workers_seen():
    with db.tx() as c:
        return c.execute("SELECT count(DISTINCT pid) AS n FROM crash_log").fetchone()["n"]

def step(version, generation):
    note(version, "start")
    if mode == "fail":
        raise RuntimeError("always")
    if mode == "kill":
        os.kill(os.getpid(), 9)
    end = time.monotonic() + (float(mode) if mode[0].isdigit() else 1000 if mode == "hang" else 0)
    while time.monotonic() < end:
        time.sleep(0.05)
    while mode == "both" and workers_seen() < 2:  # so the first worker, once it is full, leaves jobs for the other
        time.sleep(0.05)
    print("work done", flush=True)
    note(version, "end")

def answer(request):
    model = json.loads(request.content)["model"]
    note(os.environ["ASKED"], model)
    if mode == "asking":
        time.sleep(0.5)  # both calls are on their way
        os.kill(os.getpid(), 9)
    return httpx.Response(200, json={{"provider": "openai", "model": model, "choices": [{{"message": {{"content": json.dumps({ANSWER!r})}}}}],
                                     "usage": {{"cost": 0.001}}}})

openrouter.client = httpx.Client(base_url="https://x.test", transport=httpx.MockTransport(answer))
if mode in ("saved", "settled"):  # the real step, then death: after the answers are saved, or after the form settled
    real, accept = first_pass.step, first_pass.accept
    def die(*a):
        os.kill(os.getpid(), 9)
    if mode == "saved":
        first_pass.accept = die
    else:
        first_pass.step = lambda *a: (real(*a), die())
elif mode not in ("real", "asking"):
    first_pass.step = step
if mode == "unrecorded":  # the connection breaks at the one moment when the end of the first job is written down
    finish = jobs.queue.job_manager.finish_job
    async def broken(*a, **k):
        jobs.queue.job_manager.finish_job = finish
        raise ConnectionError
    jobs.queue.job_manager.finish_job = broken
run.main()
"""


class Workers:
    def __init__(self, folder: Path) -> None:
        self.folder, self.all = folder, list[subprocess.Popen[bytes]]()

    def start(self, mode: str, jobs: int = 1, asked: str = "", **more: str) -> subprocess.Popen[bytes]:
        name = f"crash_{uuid.uuid4().hex[:8]}"
        env = os.environ | {"PYTHONPATH": str(ROOT), "PGAPPNAME": name, "OPENROUTER_API_KEY": "made-up", "ASKED": asked} | more
        with (self.folder / f"{len(self.all)}.log").open("wb") as log:  # in its own folder, so no .env is read
            p = subprocess.Popen([sys.executable, "-c", WORKER, mode, "first_pass", "--jobs", str(jobs)], env=env,
                                 cwd=self.folder, stdout=log, stderr=log)
        p.args = name
        self.all.append(p)
        return p

    def log(self, p: subprocess.Popen[bytes]) -> str:
        return (self.folder / f"{self.all.index(p)}.log").read_text()


@pytest.fixture
def workers(tmp_path: Path) -> Iterator[Workers]:
    with tx() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS crash_log (id bigserial, version_id text, pid int, what text,
                     at timestamptz DEFAULT clock_timestamp())""")
        c.execute("UPDATE procrastinate_jobs SET status = 'cancelled' WHERE status = 'todo'")
    w = Workers(tmp_path)
    yield w
    for p in w.all:
        p.kill()
        p.wait()
    with tx() as c:
        c.execute("DROP TABLE crash_log")  # other tests look at the tables there are


def add(version: str = "") -> str:
    version = version or f"made-up-{uuid.uuid4().hex}"
    with tx() as c:
        enqueue(c, "first_pass", version, 1)
    return version


def ready() -> str:
    """A station form that queue 1 has finished with."""
    version = Place().versions[0]
    storage.put("derived/test/a.jpg", b"picture", "image/jpeg")
    a = "derived/test/a.jpg"
    prep = {"page": a, "original": a, "table": a, "crops": dict.fromkeys(GOOD, a), "boxes": dict.fromkeys(GOOD, a),
            "looks": images.LOOKS, "gate": True, "why": "", "empty_boxes": [], "other_station": False}
    with tx() as c:
        assert settle.advance(c, version, 1, "preprocessed")
        c.execute("UPDATE form_versions SET prep = %s WHERE id = %s", (Jsonb(prep), version))
    return add(version)


def job(version: str) -> Row:
    with tx() as c:
        rows = c.execute("SELECT id, status::text, attempts, worker_id FROM procrastinate_jobs WHERE queue_name = 'first_pass' "
                         "AND args->>'version_id' = %s", (version,)).fetchall()
    assert len(rows) == 1
    return rows[0]


def noted(version: str) -> list[str]:
    with tx() as c:
        return [r["what"] for r in c.execute("SELECT what FROM crash_log WHERE version_id = %s ORDER BY id", (version,))]


def wait(check: Callable[[], object], seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.05)


def ended(version: str, status: str = "succeeded") -> Callable[[], bool]:
    return lambda: job(version)["status"] == status
