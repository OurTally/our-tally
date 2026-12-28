"""Help shows a random number that this person has not seen, also when the page is opened again."""
import json
from itertools import pairwise
from typing import Any

import pytest
from crowd_kit import Phone, ask, clean, form, known_items, one, sql

from app.limits import LIMITS

__all__ = ["clean"]


def again(p: Phone, claim: Any) -> Any:
    """The page is opened again: it gives back the number it showed."""
    reply = p.web.post("/tasks/next", json={"leave": claim["claim_id"]})
    assert reply.status_code in (200, 204), reply.text
    return reply.json() if reply.status_code == 200 else None


def task_of(claim: Any) -> str:
    return str(one("SELECT task_id FROM claims WHERE id = %s", claim["claim_id"]))


def test_opening_again_gives_another_number() -> None:
    all_tasks = {ask(form()) for _ in range(6)}
    p = Phone()
    claims = [p.next()]
    for _ in range(5):
        claims.append(again(p, claims[-1]))
    assert {task_of(x) for x in claims} == all_tasks  # each one once
    assert one("SELECT count(*) FROM claims WHERE helper_id = %s AND state = 'active'", p.id) == 1
    assert p.answer(claims[0]).json()["code"] == "claim_expired"  # typed for the first photo: never saved with another


def test_a_lost_reply_gives_the_same_number() -> None:
    for _ in range(5):
        ask(form())
    p = Phone()
    first = p.next()
    second = again(p, first)
    assert second["claim_id"] != first["claim_id"]
    assert again(p, first) == again(p, first) == second == p.next()


def test_two_tabs() -> None:
    for _ in range(5):
        ask(form())
    p = Phone()
    one_tab = p.next()
    other_tab = again(p, one_tab)
    assert p.answer(one_tab, "11").json()["code"] == "claim_expired"
    assert p.next() == other_tab  # the first tab now shows the same photo as the second
    assert p.answer(other_tab, "22").json() == {"received": True}
    kept = sql("SELECT id, answer FROM claims WHERE helper_id = %s AND answer IS NOT NULL", p.id)
    assert [(k["id"], k["answer"]["candidate_1"]["value"]) for k in kept] == [(other_tab["claim_id"], 22)]


def test_nobody_gives_back_the_number_of_someone_else() -> None:
    ask(form())
    ask(form())
    p, other = Phone(), Phone()
    claim = p.next()
    other.next()
    again(other, claim)
    assert p.next() == claim


@pytest.mark.parametrize("answered", [True, False])
def test_a_number_made_again_was_still_seen(answered: bool) -> None:
    v = form()
    old = ask(v)
    p = Phone()
    claim = p.next()
    if answered:
        p.answer(claim)
    sql("UPDATE tasks SET state = 'cancelled' WHERE id = %s", old)
    made_again, other = ask(v), ask(form())
    shown = again(p, claim)
    assert task_of(shown) == other
    p.answer(shown)
    last = p.next()
    assert last is None if answered else task_of(last) == made_again  # answered: never again


def test_what_was_seen_comes_back_when_nothing_else_is_left() -> None:
    ask(form())
    ask(form())
    p = Phone()
    first = p.next()
    second = again(p, first)
    assert task_of(first) != task_of(second)
    p.answer(second)
    back = p.next()
    assert task_of(back) == task_of(first) and back["close_up_url"] != first["close_up_url"]  # the old address stays closed
    assert p.web.get(first["close_up_url"]).status_code == 404
    p.answer(back)
    assert p.next() is None and again(p, back) is None
    assert one("SELECT count(*) FROM claims WHERE helper_id = %s AND state = 'answered'", p.id) == 2


def test_other_forms_come_first() -> None:
    v, w = form(), form()
    for field in ("candidate_1", "candidate_2", "total"):
        ask(v, field=field)
        ask(w, field=field)
    p = Phone()
    seen = []
    for _ in range(6):
        claim = p.next()
        seen.append(one("SELECT version_id FROM tasks WHERE id = %s", task_of(claim)))
        p.answer(claim)
    assert all(a != b for a, b in pairwise(seen)), seen


def test_opening_again_is_no_way_to_choose() -> None:
    """After too many releases the person keeps the number they have, without an error."""
    most = LIMITS["release"][0]
    for _ in range(most + 4):
        ask(form())
    p = Phone()
    first = claim = p.next()
    for _ in range(most):
        after = again(p, claim)
        assert after["claim_id"] != claim["claim_id"]
        assert again(p, first if claim != first else {"claim_id": "clm_x"}) == after  # nothing is given back, so nothing counts
        claim = after
    assert again(p, claim) == claim
    assert p.answer(claim).status_code == 200


def test_a_known_item_that_was_left_looks_like_any_other() -> None:
    known_items(2)
    new = Phone(trusted=False)
    first = new.next()
    second = again(new, first)
    third = again(new, second)
    assert first.keys() == second.keys() == third.keys()
    assert task_of(first) != task_of(second) and task_of(third) in (task_of(first), task_of(second))
    assert new.answer(third, "7").json() == {"received": True}


def test_a_number_says_nothing_about_who_it_is_for() -> None:
    """A name could sway the person who reads. The photo of the whole form shows names; that cannot be hidden."""
    v = form()
    people = sql("SELECT c.name, c.party FROM candidates c JOIN forms f USING (seat_id) JOIN form_versions v ON v.form_id = f.id WHERE v.id = %s", v)
    words = [x.lower() for p in people for x in (p["name"], p["party"]) if x]
    assert words
    ask(v, field="candidate_2")
    claim = Phone().next()
    text = json.dumps(claim).lower()
    assert claim["row_label"] is None
    assert not [word for word in (*words, "candidate", v) if word in text], text
    sql("UPDATE tasks SET state = 'cancelled' WHERE state = 'open'")
    ask(v, kind="whole_form", field="whole_form")
    whole = Phone().next()
    assert whole["fields"][0]["label"] == "Row 1"
    assert not [word for word in words if word in json.dumps(whole).lower()]
