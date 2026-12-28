"""Practice questions hidden among real ones, and what the answers of one person do."""
from typing import Any

import pytest
from crowd_kit import Phone, ask, clean, form, known_items, one, result, sql, state

from app import practice
from app.db import tx

__all__ = ["clean"]
NEEDED, DUE = practice.needed, practice.due


@pytest.fixture(autouse=True)
def as_in_the_app(clean: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(practice, "needed", NEEDED)
    monkeypatch.setattr(practice, "due", DUE)


def seen_by_ai(v: str) -> None:
    for model, value in (("a", 45), ("b", 46)):
        r = one("""INSERT INTO readings (version_id, pass, model, generation, prompt_sha, images_sha, raw)
                   VALUES (%s, 'first_pass', %s, 1, 'p', 'i', '{"picture": "prepared"}') RETURNING id""", v, model)
        sql("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, 'candidate_1', %s, %s, 'written')", r, str(value), value)


def practise(p: Phone, claim: Any, real: str = "45") -> bool:
    """Answer rightly. Was it a practice question?"""
    known = one("SELECT reason = 'known' FROM tasks t JOIN claims k ON k.task_id = t.id WHERE k.id = %s", claim["claim_id"])
    assert p.answer(claim, "7" if known else real).status_code == 200
    return bool(known)


def test_everyone_gets_one_to_five_and_every_real_answer_counts_in_the_end() -> None:
    with tx() as c:
        assert {NEEDED(c, {"id": f"hlp_{n}"}, 0) for n in range(200)} == {1, 2, 3, 4, 5}
    known_items(20)
    real = [ask(form()) for _ in range(12)]
    p, asked = Phone(trusted=False), []
    while claim := p.next():
        asked.append(practise(p, claim))
    assert asked.count(False) == 12 and 1 <= asked.count(True) <= 5
    assert one("SELECT count(*) FROM claims WHERE helper_id = %s AND counts AND task_id = ANY(%s)", p.id, real) == 12


def test_nobody_practises_when_there_is_no_real_question() -> None:
    known_items(5)
    assert Phone(trusted=False).next() is None


@pytest.mark.parametrize(("text", "end"), [("46", "agreed"), ("999", "reviewer")])
def test_one_person_is_enough_once_they_passed(text: str, end: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(practice, "CHANCE", 0.0)  # the real one comes first here
    sql("""UPDATE settings SET value = '{"normal": 1, "close_or_disputed": 5}' WHERE key = 'answers_needed'""")
    known_items(5)
    v = form()
    seen_by_ai(v)
    t, p = ask(v), Phone(trusted=False)
    assert not practise(p, p.next(), text)
    assert (state(t), result(v)) == ("open", None), "not before they passed"
    while claim := p.next():
        assert practise(p, claim)
    row = result(v)
    assert state(t) == end and (row["value"] if row else None) == (46 if end == "agreed" else None)


def test_passing_does_not_count_an_answer_about_a_form_they_marked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(practice, "CHANCE", 0.0)
    known_items(5)
    v = form()
    t, p = ask(v), Phone(trusted=False)
    claim = p.next()
    assert p.web.post("/reports", json={"version_id": v, "problem": "bad_photo"}).status_code == 200
    practise(p, claim)
    while claim := p.next():
        practise(p, claim)
    assert one("SELECT trusted FROM helpers WHERE id = %s", p.id)
    assert one("SELECT count(*) FROM claims WHERE task_id = %s AND counts", t) == 0
