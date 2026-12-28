"""The real app for one test: its own database, storage bucket, API and workers. Only the AI provider is fake."""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import boto3
import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from tests.e2e.fake_ai import Eyes, FakeAI

REPO = Path(__file__).resolve().parents[2]
SERVER = os.environ.get("TEST_SERVER", "postgresql://ourtally:ourtally@127.0.0.1:55432")
NAME = os.environ.get("TEST_DB", "test_e2e")
NAME = NAME if NAME.endswith("e2e") else f"{NAME}_e2e"  # another test in this run may be using TEST_DB


def free_ports() -> int:
    """The first of two free ports in a row, so that two runs of these tests can share a computer."""
    for port in (58200 + (os.getpid() + n) % 50 * 2 for n in range(50)):
        with socket.socket() as a, socket.socket() as b:
            try:
                a.bind(("127.0.0.1", port))
                b.bind(("127.0.0.1", port + 1))
            except OSError:
                continue
            return port
    raise RuntimeError("no free port")


PORT = free_ports()
SITE = f"http://127.0.0.1:{PORT}"
S3 = {"endpoint_url": "http://127.0.0.1:57070", "aws_access_key_id": "ourtally",
      "aws_secret_access_key": "ourtally-local-only", "region_name": "us-east-1"}
ACCOUNTS = """import json; from app import service_accounts as s; from app.routes.staff import invite; from app.db import pool
print(json.dumps({"scraper": s.create("scraper"), "admin": invite("admin", "admin"),
  "reviewers": [invite(f"reviewer-{i}", "reviewer") for i in range(3)]})); pool.close()"""


class Stack:
    def __init__(self, folder: Path) -> None:
        # A folder without .env, so that no real key can ever be picked up. The app is a copy, so edits do not mix into a run.
        shutil.copytree(REPO / "app", folder / "app", ignore=shutil.ignore_patterns("__pycache__", ".env*"))
        for name in ("db", "web", "tests"):
            (folder / name).symlink_to(REPO / name)
        self.folder, self.processes = folder, dict[str, subprocess.Popen[bytes]]()
        bucket = NAME.replace("_", "-") + "-forms"
        self.env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR") if k in os.environ} | {
            "DATABASE_URL": f"{SERVER}/{NAME}", "S3_BUCKET": bucket, "SITE_URL": SITE, "FAKE_AI": f"http://127.0.0.1:{PORT + 1}",
            "OPENROUTER_API_KEY": "made-up-key-for-the-fake-provider", "PYTHONDONTWRITEBYTECODE": "1", "LOCAL": "true"}
        self.s3, self.bucket = boto3.client("s3", **S3), bucket  # type: ignore[call-overload]
        self.eyes = Eyes(self.s3, bucket)
        self.ai = FakeAI(self.eyes, PORT + 1)

    @contextmanager
    def db(self, write: bool = False) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        """One moment of the database: everything read here belongs together."""
        end = time.monotonic() + 60
        while True:
            try:
                connection = psycopg.connect(f"{SERVER}/{NAME}", row_factory=dict_row)
                break
            except psycopg.OperationalError:  # other test runs on this server can hold every connection for a while
                if time.monotonic() > end:
                    raise
                time.sleep(0.5)
        with connection as c:
            c.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            c.read_only = not write
            yield c

    def run(self, *args: str) -> str:
        done = subprocess.run([sys.executable, *args], cwd=self.folder, env=self.env, capture_output=True, text=True,
                              timeout=60, check=False)
        assert done.returncode == 0, done.stdout[-2000:] + done.stderr
        return done.stdout

    def begin(self, name: str, *args: str) -> None:
        log = (self.folder / f"{name}.log").open("ab")
        self.processes[name] = subprocess.Popen([sys.executable, "-m", *args], cwd=self.folder, env=self.env, stdout=log, stderr=log)

    def take_turn(self) -> None:
        self.turn = psycopg.connect(f"{SERVER}/postgres", autocommit=True)  # held until down(), as the lock ends with it
        if not self.turn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (NAME,)).fetchone()[0]:
            self.turn.close()
            pytest.exit(f"another run uses the database {NAME}, and starting would delete it: set TEST_DB to a name of your own", 2)

    def up(self) -> None:
        with psycopg.connect(f"{SERVER}/postgres", autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{NAME}" WITH (FORCE)')
            c.execute(f'CREATE DATABASE "{NAME}"')
        self.empty_bucket()
        self.run("-m", "app.setup")
        with self.db(write=True) as c:  # people must also be able to disagree here
            c.execute("""UPDATE settings SET value = '{"normal": 3, "close_or_disputed": 5}' WHERE key = 'answers_needed'""")
        self.accounts = json.loads(self.run("-c", ACCOUNTS))
        self.begin("api", "uvicorn", "tests.e2e.api:app", "--host", "127.0.0.1", "--port", str(PORT), "--proxy-headers",
                   "--forwarded-allow-ips", "*", "--no-access-log")
        self.begin("workers", "tests.e2e.worker", "preprocess", "first_pass", "second_pass", "--jobs", "4")
        self.wait(self.alive, "the API to start")

    def alive(self) -> bool:
        try:
            return httpx.get(f"{SITE}/healthz").status_code == 200
        except httpx.HTTPError:
            return False

    def spot_checks(self, most: int) -> None:
        """What the workers do every five minutes, when an admin ordered a random sample of numbers that nobody doubts."""
        with self.db(write=True) as c:
            c.execute("UPDATE settings SET value = to_jsonb(%s::int) WHERE key = 'checks_open'", (most,))
            c.execute("UPDATE sampling SET forms = 500")
        self.run("-c", "from app.sampling import check_counted_forms; check_counted_forms(0)")

    def ten_minutes_pass(self) -> int:
        """Helpers are not offered a marked number until AI has looked again, or for ten minutes. The look never comes for
        a mark made while AI was still reading the form. Returns how many marks that was."""
        with self.db(write=True) as c:
            return c.execute("""UPDATE reports r SET at = r.at - interval '1 hour' FROM tasks t WHERE t.id = r.task_id
                                AND t.ai_look = 'waiting' AND t.state = 'open'""").rowcount

    def empty_bucket(self) -> None:
        if self.bucket not in {b["Name"] for b in self.s3.list_buckets()["Buckets"]}:
            return
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket):
            for item in page.get("Contents", []):
                self.s3.delete_object(Bucket=self.bucket, Key=item["Key"])

    def down(self) -> None:
        for p in self.processes.values():
            p.send_signal(signal.SIGTERM)
        for p in self.processes.values():
            try:
                p.wait(20)
            except subprocess.TimeoutExpired:
                p.kill()
        self.ai.server.shutdown()
        self.ai.server.server_close()
        self.empty_bucket()
        self.turn.close()

    def log(self, name: str) -> str:
        return (self.folder / f"{name}.log").read_text()

    def wait(self, ready: Any, what: str, seconds: float = 600) -> None:
        end = time.monotonic() + seconds
        while not ready():
            for name, p in self.processes.items():
                assert p.poll() is None, f"{name} stopped by itself\n{self.log(name)[-3000:]}"
            if time.monotonic() > end:
                raise AssertionError(f"waited {seconds} s for {what}\n{self.log('workers')[-3000:]}")
            time.sleep(0.1)

    def jobs_left(self) -> int:
        with self.db() as c:
            row = c.execute("""SELECT count(*) AS n, count(*) FILTER (WHERE scheduled_at > now() + interval '2 minutes') AS later
                               FROM procrastinate_jobs WHERE status IN ('todo', 'doing')""").fetchone()
        assert row and not row["later"], f"AI calls were paused\n{self.log('workers')[-3000:]}"
        return int(row["n"])

    def quiet(self) -> None:
        """Wait until the workers have nothing left to do."""
        self.wait(lambda: self.jobs_left() == 0, "the workers to finish")


@contextmanager
def running() -> Iterator[Stack]:
    with tempfile.TemporaryDirectory(prefix="ourtally-e2e-") as folder:
        stack = Stack(Path(folder))
        stack.take_turn()
        try:
            stack.up()
            yield stack
        finally:
            stack.down()
