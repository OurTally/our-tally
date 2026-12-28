"""Database access. Use `with tx() as c:` for every change: it commits at the end, or undoes everything on error."""
import os
import secrets
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from psycopg import Connection
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.config import settings

Row = dict[str, Any]
Conn = Connection[Row]


def address() -> str:
    """Where the database is. A test never gets a real one, wherever its file is: only tests/conftest.py names a throwaway
    database, and pytest does not load that for a file outside tests/. Programs that a test starts inherit PYTEST_VERSION."""
    name = str(conninfo_to_dict(settings.database_url).get("dbname") or "")
    if ("pytest" in sys.modules or {"PYTEST_VERSION", "TEST_DB"} & os.environ.keys()) and not name.startswith("test_"):
        raise RuntimeError(f"Tests may only use a database whose name starts with test_, not {name!r}. Keep test files in tests/.")
    return settings.database_url


pool: ConnectionPool[Conn] = ConnectionPool(
    address(), min_size=0, max_size=settings.db_pool_size, open=False, check=ConnectionPool.check_connection,
    kwargs={"row_factory": dict_row, "options": "-c timezone=UTC"},  # whatever the server's own time zone is
)


@contextmanager
def tx() -> Iterator[Conn]:
    pool.open()
    with pool.connection() as c:
        yield c


def audit(c: Conn, actor: str, action: str, detail: Row) -> None:
    """Add one line to the public, append-only change log. Call it in the same transaction as the change.
    `detail` is public: never put helper ids, cookies, IP addresses or keys in it.
    The hash of a row is public even while its number is hidden. The random `salt` stops anyone from trying every number
    until the hash fits. app.shown_log.published leaves it out of a row that hides something."""
    salted = {**detail, "salt": secrets.token_hex(16)}
    c.execute("INSERT INTO audit_log (actor, action, detail) VALUES (%s, %s, %s)", (actor, action, Jsonb(salted)))
