"""What the database itself refuses, whatever the application does. The rules are in db/schema/7_rules.sql."""
import threading

import psycopg
import pytest
from psycopg.types.json import Jsonb
from settle_kit import (
    Place,
    agreed,
    answers,
    ask,
    cells,
    n,
    one,
    people,
    place,
    reviewer,
    tasks,
    v,
    value,
    version,
    votes,
    whole_form,
)

from app.db import tx
from app.tasks import same

__all__ = ["agreed", "place", "v"]
NEW_TASK = """INSERT INTO tasks (version_id, kind, field, reason, priority, answers_needed, max_answers, state, result)
              VALUES (%s, 'number', 'rejected', 'doubt', 1, 3, 9, %s, %s) RETURNING id"""


def refused(sql: str, *args: object) -> str:
    with pytest.raises(psycopg.errors.CheckViolation) as e, tx() as c:
        c.execute(sql, args)
    return str(e.value)


# A counted form is whole --------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["ai_agreed", "people_confirmed", "under_review"])
def test_a_form_without_numbers_cannot_be_counted(v: str, status: str) -> None:
    assert "without all its numbers" in refused("UPDATE form_versions SET votes_status = %s WHERE id = %s", status, v)


@pytest.mark.parametrize("field", sorted(votes().keys() - {"registered"}))
def test_a_counted_form_cannot_lose_a_number(agreed: str, field: str) -> None:
    refused("DELETE FROM field_results WHERE version_id = %s AND field = %s", agreed, field)
    refused("UPDATE field_results SET field = 'detail_x' WHERE version_id = %s AND field = %s", agreed, field)
    assert version(agreed)["votes_status"] == "ai_agreed"


def test_a_counted_file_cannot_lose_its_form(agreed: str) -> None:
    with tx() as c:
        c.execute("UPDATE forms SET current_version_id = NULL WHERE current_version_id = %s", (agreed,))
    refused("UPDATE form_versions SET form_id = NULL WHERE id = %s", agreed)


def test_a_ward_form_is_never_counted(place: Place) -> None:
    with tx() as c:
        b = place.publish(c, place.form(c, "36B", area=place.ward))
    refused("UPDATE form_versions SET votes_status = 'ai_agreed' WHERE id = %s", b)


def test_removing_a_number_while_another_counts_the_form(agreed: str) -> None:
    """Each transaction alone would leave a whole form or an uncounted one."""
    with tx() as c:
        c.execute("UPDATE form_versions SET votes_status = 'needs_people' WHERE id = %s", (agreed,))
    failed: list[Exception] = []

    def remove() -> None:
        try:
            with tx() as c:
                c.execute("DELETE FROM field_results WHERE version_id = %s AND field = 'total'", (agreed,))
        except psycopg.Error as e:
            failed.append(e)

    with tx() as c:
        c.execute("UPDATE form_versions SET votes_status = 'ai_agreed' WHERE id = %s", (agreed,))
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        other = threading.Thread(target=remove)
        other.start()
        other.join(1)  # it waits for this transaction
    other.join(10)
    assert [type(e) for e in failed] == [psycopg.errors.CheckViolation] and value(agreed, "total") == 100


# A decided task has its answers --------------------------------------------------------------------------------

@pytest.mark.parametrize("state", ["agreed", "resolved"])
def test_a_decision_cannot_be_made_up(agreed: str, state: str) -> None:
    result = Jsonb(cells({"rejected": n(9)}))
    assert "too few answers" in refused(NEW_TASK, agreed, state, result)
    task = ask(agreed, "rejected")
    refused("UPDATE tasks SET state = %s, result = %s WHERE id = %s", state, result, task)
    refused("UPDATE tasks SET state = %s, result = NULL WHERE id = %s", state, task)


def test_the_result_must_be_what_enough_people_said(agreed: str) -> None:
    task = ask(agreed, "rejected")
    needed = tasks(agreed)["rejected"]["answers_needed"]
    decide = "UPDATE tasks SET state = 'agreed', result = %s WHERE id = %s"
    with tx() as c:
        answers(c, str(task), {"rejected": n(3)}, needed - 1)
        answers(c, str(task), {"rejected": n(9)}, 1)
    refused(decide, Jsonb(cells({"rejected": n(3)})), task)
    with tx() as c:
        answers(c, str(task), {"rejected": n(3)}, 1, networks=50)
        answers(c, str(task), {"rejected": n(3)}, 1, counts=False)
    refused(decide, Jsonb(cells({"rejected": n(3)})), task)  # the same network again, and one that does not count
    refused(decide, Jsonb(cells({"rejected": n(9)})), task)


def test_a_decided_task_stays_as_it_is(agreed: str) -> None:
    task = ask(agreed, "rejected")
    people(agreed, "rejected", n(3))
    for change in ("result = '{\"rejected\": {\"as_written\": \"9\", \"value\": 9, \"mark\": \"written\"}}'", "result = NULL",
                   "state = 'open'", "state = 'cancelled'", "field = 'total'", "answers_needed = 99"):
        assert "is decided and cannot change" in refused(f"UPDATE tasks SET {change} WHERE id = %s", task)


def test_a_result_must_name_the_x_of_its_task(agreed: str) -> None:
    ask(agreed, "rejected")
    people(agreed, "rejected", n(3))
    refused("UPDATE field_results SET answers_needed = 99, as_written = as_written WHERE version_id = %s AND field = 'rejected'", agreed)


def test_answers_stay_good_after_the_people_are_gone(agreed: str) -> None:
    """They may be suspended, or their visits forgotten, before a decision that waited is counted."""
    ask(agreed, "rejected")
    people(agreed, "rejected", n(3))
    with tx() as c:
        task = one(c, "SELECT task_id FROM field_results WHERE version_id = %s AND field = 'rejected'", agreed)["task_id"]
        c.execute("UPDATE helpers SET suspended = true WHERE id IN (SELECT helper_id FROM claims WHERE task_id = %s)", (task,))
        c.execute("UPDATE claims SET network_sha = NULL WHERE task_id = %s", (task,))
    with tx() as c:
        c.execute("UPDATE field_results SET as_written = as_written WHERE version_id = %s AND field = 'rejected'", (agreed,))
        c.execute("UPDATE tasks SET priority = 1 WHERE id = %s", (task,))


def test_normal_decisions_pass(agreed: str) -> None:
    ask(agreed, "whole_form", kind="whole_form")
    whole_form(agreed, votes(rejected=n(4)))
    reviewer(agreed, "total", n(100))
    assert (version(agreed)["votes_status"], value(agreed, "rejected")) == ("people_confirmed", 4)


# Emptying a table ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("table", ["candidates", "field_results", "tasks", "claims", "review_cases", "forms", "stations", "elections",
                                   "proposed_results", "comparisons", "derived_rows", "sampled_numbers", "sampling", "reports"])
def test_no_table_of_the_record_can_be_emptied(table: str) -> None:
    with pytest.raises(psycopg.errors.RaiseException, match="cannot be emptied|is insert only"), tx() as c:
        c.execute(f"TRUNCATE {table} CASCADE")


def test_the_database_compares_answers_as_the_application_does() -> None:
    given = [cells({"total": n(45)}), {"total": {"as_written": "045", "value": 45, "mark": "written"}}, cells(votes()), {"not_usable": True},
             {"x": {"as_written": "", "value": None, "mark": "blank"}}, {"x": {"as_written": "a1", "value": None, "mark": "written"}}]
    with tx() as c:
        for answer in given:
            assert one(c, f"SELECT same_answer(%s) IS NOT DISTINCT FROM {same('%s::jsonb')} AS yes", Jsonb(answer), Jsonb(answer))["yes"], answer
