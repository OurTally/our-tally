"""Tests run against the real local database and storage (`docker compose up -d db s3`), in a throwaway database.
Set TEST_DB to a name of your own when several test runs share one server."""
import os
from collections.abc import Iterator

import psycopg
import pytest

BASE = os.environ.get("TEST_SERVER", "postgresql://ourtally:ourtally@127.0.0.1:55432")
NAME = os.environ.get("TEST_DB", "test_main")
if not NAME.startswith("test_"):
    raise RuntimeError("TEST_DB must start with test_")
os.environ["DATABASE_URL"] = f"{BASE}/{NAME}"
os.environ["S3_BUCKET"] = NAME.replace("_", "-") + "-forms"
os.environ["LOCAL"] = "true"  # no real secrets here
os.environ["OPENROUTER_API_KEY"] = ""  # tests never make paid calls


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    with psycopg.connect(f"{BASE}/postgres", autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{NAME}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{NAME}"')
    from app.setup import main

    main()
    yield
    from app.db import pool

    pool.close()
