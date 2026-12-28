"""Database access. Use `with tx() as c:` for every change: it commits at the end, or undoes everything on error."""
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.config import settings

Row = dict[str, Any]
Conn = Connection[Row]
pool: ConnectionPool[Conn] = ConnectionPool(
    settings.database_url, min_size=0, max_size=20, open=False, kwargs={"row_factory": dict_row}
)


@contextmanager
def tx() -> Iterator[Conn]:
    pool.open()
    with pool.connection() as c:
        yield c


def audit(c: Conn, actor: str, action: str, detail: Row) -> None:
    """Add one line to the public, append-only change log. Call it in the same transaction as the change.
    `detail` is public: never put helper ids, cookies, IP addresses or keys in it."""
    c.execute("INSERT INTO audit_log (actor, action, detail) VALUES (%s, %s, %s)", (actor, action, Jsonb(detail)))
