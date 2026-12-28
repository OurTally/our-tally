"""A number settles only with enough evidence."""
import uuid

import psycopg
import pytest
from psycopg.types.json import Jsonb
from settle_kit import (
    BLANK,
    agreed,
    answers,
    ask,
    cells,
    log,
    n,
    one,
    place,
    read_by,
    report,
    result,
    reviewer,
    tasks,
    v,
    value,
    version,
    votes,
)

from app import checks, settle
from app.checks import Value
from app.db import Conn, audit, tx

__all__ = ["agreed", "place", "v"]


@pytest.mark.parametrize("case", ["none", "too few", "two networks", "suspended", "not counted", "other answers", "reviewer's task"])
def test_people_settle_only_with_enough_answers_of_their_own(agreed: str, case: str) -> None:
    task = ask(agreed, "rejected")
    assert task
    with tx() as c:
        if case == "too few":
            answers(c, task, {"rejected": n(9)}, 4)
        elif case == "other answers":
            answers(c, task, {"rejected": n(8)}, 5)
        elif case != "none":
            answers(c, task, {"rejected": n(9)}, 5, networks=2 if case == "two networks" else 99, counts=case != "not counted")
        if case == "suspended":
            c.execute("UPDATE helpers SET suspended = true WHERE id IN (SELECT helper_id FROM claims WHERE task_id = %s)", (task,))
        if case == "reviewer's task":
            c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s", (task,))
        assert not settle.settle_task(c, task, cells({"rejected": n(9)}), "people", "r")
        assert not settle.settle_task(c, task, cells({"rejected": n(9)}), "reviewer", "r"), "no reviewer has decided"
    assert value(agreed, "rejected") == 3
    assert {**tasks(agreed), **tasks(agreed, "reviewer")}.keys() == {"rejected"}


@pytest.mark.parametrize("case", ["none", "one", "same model", "disagree", "old generation", "no gate", "not prepared"])
def test_ai_needs_two_different_models_that_agree(v: str, case: str) -> None:
    with tx() as c:
        if case != "not prepared":
            settle.advance(c, v, 1, "preprocessed")
        gate = "false" if case == "no gate" else "true"
        c.execute("UPDATE form_versions SET prep = %s::jsonb WHERE id = %s", (f'{{"gate": {gate}}}', v))
        if case != "none":
            read_by(c, v, 1, "a", votes())
        if case not in ("none", "one"):
            read_by(c, v, 7 if case == "old generation" else 1, "a" if case == "same model" else "b",
                    votes(objected=n(1)) if case == "disagree" else votes())  # fmt: skip
    if case == "not prepared":
        with tx() as c:
            assert not settle.settle_ai(c, v, 1, votes())
    else:
        with pytest.raises(ValueError, match="no two different models"), tx() as c:
            settle.settle_ai(c, v, 1, votes())
    assert result(v, "total") is None


def test_without_a_gate_a_stronger_model_must_agree_and_the_readings_are_kept(v: str) -> None:
    with tx() as c:
        settle.advance(c, v, 1, "escalated")
        ids = [read_by(c, v, 1, "a", votes()), read_by(c, v, 1, "b", votes()), read_by(c, v, 1, "c", votes(), "second_pass")]
        assert settle.settle_ai(c, v, 1, votes())
    row = result(v, "total")
    assert row and row["reading_ids"] == [ids[0], ids[2]]


def test_a_mark_on_a_doubt_needs_the_reviewers_of_a_disputed_task(agreed: str) -> None:
    ask(agreed, "rejected", "doubt")
    task = report(agreed, "rejected")
    assert task
    with tx() as c:
        c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s", (task,))
        staff = one(c, "INSERT INTO staff (handle, role) VALUES (%s, 'reviewer') RETURNING id", uuid.uuid4().hex)["id"]
        c.execute("INSERT INTO review_cases (task_id, staff_id, decision, reason, decided_at) VALUES (%s, %s, %s, 'r', now())",
                  (task, staff, Jsonb(cells({"rejected": n(3)}))))  # fmt: skip
        assert not settle.settle_task(c, task, cells({"rejected": n(3)}), "reviewer", "r")


@pytest.mark.parametrize("change", [
    "reading_ids = reading_ids[1:1] || reading_ids[1:1]", "reading_ids = ARRAY[0, 0]", "value = 61", "settled_by = 'reviewer'",
    "settled_by = 'people', answers_needed = 3", "mark = 'blank', value = NULL", "value = NULL",
    "settled_by = 'reviewer', task_id = (SELECT id FROM tasks ORDER BY created_at LIMIT 1)",
])  # fmt: skip
def test_the_database_refuses_results_without_evidence(agreed: str, change: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation), tx() as c:
        c.execute(f"UPDATE field_results SET {change} WHERE version_id = %s AND field = 'candidate_1'", (agreed,))


def test_audit_rows_are_chained_at_the_end_and_vanish_with_a_rollback(agreed: str) -> None:
    with tx() as c:
        audit(c, "t", "outer", {"version_id": agreed})
        assert one(c, "SELECT count(*) AS n FROM audit_log WHERE action = 'outer' AND detail->>'version_id' = %s", agreed)["n"] == 0
        try:
            with c.transaction():
                audit(c, "t", "undone", {"version_id": agreed})
                raise ZeroDivisionError
        except ZeroDivisionError:
            pass
        with tx() as other:  # someone else can write and commit meanwhile
            audit(other, "t", "meanwhile", {"version_id": agreed})
    assert [r["action"] for r in log(agreed)][-2:] == ["meanwhile", "outer"]
    with tx() as c:
        assert one(c, "SELECT count(*) AS n FROM audit_waiting")["n"] == 0


@pytest.mark.parametrize(("first", "second", "step", "enough"), [
    ("prepared", "prepared", "first_pass", True), ("original", "original", "first_pass", True),
    ("prepared", "original", "first_pass", False), ("prepared", "both", "second_pass", True),
    ("original", "both", "second_pass", True), ("both", "both", "second_pass", False), ("prepared", "marked", "second_pass", False),
    ("marked", "marked", "second_pass", False), (None, None, "first_pass", False),
])  # fmt: skip
def test_two_readings_count_together_only_when_they_saw_the_same_picture(
    v: str, first: str | None, second: str | None, step: str, enough: bool
) -> None:
    with tx() as c:
        c.execute("""UPDATE form_versions SET prep = '{"gate": true}' WHERE id = %s""", (v,))
        settle.advance(c, v, 1, "preprocessed")
        read_by(c, v, 1, "a", votes(), "second_pass" if first == "both" else "first_pass", picture=first)
        read_by(c, v, 1, "b", votes(), step, second)
        if enough:
            assert settle.settle_ai(c, v, 1, votes())
        else:
            with pytest.raises(ValueError, match="no two different models"):
                settle.settle_ai(c, v, 1, votes())


def test_a_suspended_reviewer_does_not_decide(agreed: str) -> None:
    ask(agreed, "rejected", "doubt")
    task = tasks(agreed)["rejected"]["id"]
    with tx() as c:
        c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s", (task,))
        staff = one(c, "INSERT INTO staff (handle, role, suspended) VALUES (%s, 'reviewer', true) RETURNING id", uuid.uuid4().hex)["id"]
        c.execute("INSERT INTO review_cases (task_id, staff_id, decision, reason, decided_at) VALUES (%s, %s, %s, 'r', now())",
                  (task, staff, Jsonb(cells({"rejected": n(9)}))))  # fmt: skip
        assert not settle.settle_task(c, task, cells({"rejected": n(9)}), "reviewer", "r")


def crowd(c: Conn, task: str, field: str, x: Value) -> bool:
    answers(c, task, {field: x}, 5)
    return settle.settle_task(c, task, cells({field: x}), "people", "r")


def test_people_cannot_settle_a_number_no_ai_reading_saw(agreed: str) -> None:
    task = ask(agreed, "candidate_1")
    assert task
    with tx() as c:
        assert not crowd(c, task, "candidate_1", n(999))
        assert settle.ai_saw(c, task, cells({"candidate_1": n(999)})) is False
        assert settle.ai_saw(c, task, cells({"candidate_1": BLANK})) is False, "a blank is an answer like any other"
        assert settle.ai_saw(c, task, cells({"candidate_1": Value("060", 60, "written")})) is True
        assert settle.ai_saw(c, task, cells(votes(candidate_1=n(999)))) is False, "one unseen number is enough"
        assert settle.ai_saw(c, task, cells(votes())) is True
        c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s", (task,))
    assert value(agreed, "candidate_1") == 60
    reviewer(agreed, "candidate_1", n(999))
    row = result(agreed, "candidate_1")
    assert version(agreed)["votes_status"] == "under_review" and row and row["value"] == 60, "it waits for the other numbers"


@pytest.mark.parametrize("reading", ["none", "unreadable", "earlier generation"])
def test_people_settle_when_no_ai_reading_says_anything(v: str, reading: str) -> None:
    with tx() as c:
        if reading == "unreadable":
            read_by(c, v, 1, "a", {"candidate_1": checks.NOT_READ})
        if reading == "earlier generation":
            read_by(c, v, 1, "a", votes())
            settle.reprocess(c, v, "r")
        task = settle.open_task(c, v, "number", "candidate_1", "doubt")
        assert task
        assert settle.ai_saw(c, task, cells({"candidate_1": n(999)})) is None
        assert crowd(c, task, "candidate_1", n(999))
    assert value(v, "candidate_1") == 999


def test_an_empty_box_and_a_dash_are_one_answer(v: str) -> None:
    """For people, for what AI saw, and for the database's own rule."""
    dash = Value("-", None, "dash_only")
    with tx() as c:
        ask(v, "objected", "doubt")
    with tx() as c:
        read_by(c, v, 1, "x", votes(objected=dash))
        task = one(c, "SELECT * FROM tasks WHERE version_id = %s AND field = 'objected'", v)
        answers(c, task["id"], {"objected": dash}, 1)
        assert not settle.settle_task(c, task["id"], cells({"objected": BLANK}), "people", "r"), "one person is too few"
        answers(c, task["id"], {"objected": Value("?", None, "unreadable")}, 5)
        answers(c, task["id"], {"objected": n(0)}, 5)
        assert not settle.settle_task(c, task["id"], cells({"objected": BLANK}), "people", "r"), "these are other answers"
        answers(c, task["id"], {"objected": BLANK}, task["answers_needed"] - 1)
        assert settle.settle_task(c, task["id"], cells({"objected": BLANK}), "people", "r")
    assert value(v, "objected") is None
