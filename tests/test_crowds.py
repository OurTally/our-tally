"""Hundreds of honest phones behind one address of a mobile company, and one person who pretends to be such a crowd."""
from collections import Counter
from typing import Any

import pytest
from crowd_kit import SITE, Phone, ask, clean, form, known_items, move, one, result, sql, state
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

from app import limits
from app.config import settings
from app.main import app
from app.routes import helpers

__all__ = ["clean"]


def new_phones(count: int, ip: str) -> list[TestClient]:
    """They share the address, and a few kinds of browser."""
    return [TestClient(app, base_url=SITE, client=(ip, 1), headers={"origin": SITE, "user-agent": f"browser {n % 4}"}) for n in range(count)]


@pytest.fixture
def bot_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "turnstile_secret", "made-up")
    monkeypatch.setattr(helpers, "passes_bot_check", lambda token: True)


def answer(web: TestClient) -> int:
    """Takes a number, looks at it and answers what is written there."""
    claim: Any = web.post("/tasks/next").json()
    assert web.get(claim["close_up_url"]).status_code == 200
    right = one("""SELECT t.known_answer->t.field->>'as_written' FROM tasks t JOIN claims k ON k.task_id = t.id WHERE k.id = %s""", claim["claim_id"])
    reply = web.post(f"/claims/{claim['claim_id']}/answer", json={"mark": "written", "as_written": right})
    return reply.status_code


def test_a_hundred_phones_on_one_address_all_start_and_answer(bot_check: None) -> None:
    known_items(5)
    webs = new_phones(100, "10.99.0.1")
    assert Counter(w.post("/helpers", json={}).status_code for w in webs) == {201: 100}
    assert Counter(answer(w) for w in webs for _ in range(5)) == {200: 500}
    network = one("SELECT network_sha FROM helpers ORDER BY created_at DESC LIMIT 1")
    assert one("SELECT count(*) FROM helpers WHERE trusted AND network_sha = %s", network) == 100


def test_without_the_bot_check_only_sixty_may_start() -> None:
    replies = [w.post("/helpers", json={}) for w in new_phones(62, "10.99.0.2")]
    assert [r.status_code for r in replies] == [201] * 60 + [429] * 2
    wait = int(replies[-1].headers["retry-after"])
    assert 3500 < wait <= 3960
    assert replies[-1].json()["detail"] == f"Too many tries from your network. Try again in {limits.in_words(wait)}."


@pytest.mark.parametrize("action", ["start_helping", "task", "answer", "image"])
def test_one_phone_alone_is_still_stopped_at_its_own_limit(bot_check: None, action: str) -> None:
    allowed, _, seconds = limits.LIMITS[action]
    request = Request({"type": "http", "client": ("10.99.0.3", 1), "headers": []})
    for _ in range(allowed):
        limits.limit(action, request, "one phone")
    with pytest.raises(HTTPException) as refused:
        limits.limit(action, request, "one phone")
    detail: Any = refused.value.detail
    assert detail["message"].startswith("Too many tries. Try again in ") and seconds >= 60
    limits.limit(action, request, "another phone")


def test_many_cookies_on_one_address_never_settle_a_number() -> None:
    t = ask(v := form())
    crowd = [Phone() for _ in range(3)]  # each takes the number on a network of its own, as only a cheat would
    claims = [p.next() for p in crowd]
    for p, claim in zip(crowd, claims, strict=True):
        move(p, "10.99.0.4")
        assert p.answer(claim, "999").json() == {"received": True}
    for n in range(40):
        assert Phone("10.99.0.4", f"browser {n}").next() is None
    assert (result(v), state(t), one("SELECT count(*) FROM counted_answers WHERE task_id = %s", t)) == (None, "open", 1)


def test_someone_whose_neighbours_answered_everything_is_told_so() -> None:
    ask(form())
    Phone("10.99.0.5").do()
    neighbour, elsewhere = Phone("10.99.0.5"), Phone("10.99.0.6")
    reply = neighbour.web.post("/tasks/next")
    assert (reply.status_code, reply.headers["nothing-left"]) == (204, "answered-nearby")
    assert elsewhere.next()
    sql("UPDATE tasks SET state = 'cancelled' WHERE state = 'open'")
    reply = neighbour.web.post("/tasks/next")
    assert reply.status_code == 204 and "nothing-left" not in reply.headers
