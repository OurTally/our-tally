"""The restricted database login that the app uses."""
import os
import secrets
from collections.abc import Iterator

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from app.db import tx
from app.setup import main as setup

ROLE = f"{os.environ['DATABASE_URL'].rpartition('/')[2]}_role"


@pytest.fixture(scope="module")
def login() -> Iterator[str]:
    password = secrets.token_hex(16)
    with pytest.MonkeyPatch.context() as m:
        m.setenv("APP_DB_USER", ROLE)
        m.setenv("APP_DB_PASSWORD", password)
        setup()
        setup()  # a second start changes nothing
    yield make_conninfo(os.environ["DATABASE_URL"], user=ROLE, password=password)
    with tx() as c:
        c.execute(f'DROP OWNED BY "{ROLE}"')
        c.execute(f'DROP ROLE "{ROLE}"')


def attack(login: str, sql: str) -> None:
    with psycopg.connect(login) as c:
        c.execute(sql)
