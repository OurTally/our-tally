"""A program that hangs must not keep the others waiting."""
import time

import psycopg
import pytest
from role_kit import login

from app.db import tx

__all__ = ["login"]


def test_the_login_gives_up_waiting(login: str) -> None:
    with psycopg.connect(login) as c:
        for name, value in (("idle_in_transaction_session_timeout", "1min"), ("lock_timeout", "30s")):
            assert c.execute("SELECT current_setting(%s)", (name,)).fetchone() == (value,)


def test_a_program_that_hangs_loses_its_locks(login: str) -> None:
    with psycopg.connect(login) as c, pytest.raises(psycopg.errors.IdleInTransactionSessionTimeout):
        c.execute("SET LOCAL idle_in_transaction_session_timeout = '200ms'")
        c.execute("SELECT pg_advisory_xact_lock(424242)")
        time.sleep(1)
        with tx() as other:
            assert other.execute("SELECT pg_try_advisory_xact_lock(424242) AS free").fetchone() == {"free": True}
        c.execute("SELECT 1")
