"""What the tests of the volunteer leaderboard share."""
from collections.abc import Iterator
from typing import Any

import pytest
from crowd_kit import Phone, one, sql
from staff_kit import Person

from app.db import Row


@pytest.fixture(autouse=True)
def empty_board(clean: None) -> Iterator[None]:
    sql("DELETE FROM leaderboard_names")
    sql("DELETE FROM leaderboard_strikes")
    yield


def hour_passes(day: bool = False) -> None:
    """The board counts up to the last full hour."""
    sql("UPDATE claims SET answered_at = answered_at - interval '61 minutes'")
    sql("UPDATE helpers SET reset_at = reset_at - interval '61 minutes'")
    sql("UPDATE leaderboard SET counted_to = '-infinity', checked_on = CASE WHEN %s THEN NULL ELSE checked_on END", day)


def join(p: Phone, name: str) -> int:
    return int(p.web.put("/helpers/me/name", json={"name": name}).status_code)


def code(p: Phone, name: str) -> tuple[int, str]:
    reply = p.web.put("/helpers/me/name", json={"name": name})
    return reply.status_code, reply.json()["code"]


def board(p: Phone) -> Row:
    reply = p.web.get("/leaders")
    assert reply.status_code == 200 and "no-store" in reply.headers["cache-control"]
    return dict(reply.json())


def name_id(name: str) -> str:
    return str(one("SELECT id FROM leaderboard_names WHERE name = %s", name))


def strike(name: str, reset: bool = False, person: Person | None = None, reason: str = "abusive") -> Any:
    return (person or Person()).web.post(f"/moderation/names/{name_id(name)}/strike", json={"reason": reason, "reset": reset})
