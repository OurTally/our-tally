"""A reviewer who decided wrong can put it right. What was decided stays on record, and nobody can try numbers until they fit."""
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from crowd_kit import clean, form, one, sql
from settle_kit import n, settle_ready, votes
from staff_kit import Person, form_of

from app import settle
from app.db import Row, tx

__all__ = ["clean"]
WHY = {"reason": "The photo hid the number"}


def status(v: str) -> str:
    return str(one("SELECT votes_status FROM form_versions WHERE id = %s", v))


def value(v: str, field: str = "candidate_1") -> Any:
    return one("SELECT value FROM field_results WHERE version_id = %s AND field = %s", v, field)


def live(v: str) -> dict[str, str]:
    return {r["field"]: r["state"] for r in sql("SELECT field, state FROM tasks WHERE version_id = %s AND state IN ('open', 'reviewer')", v)}


def case(v: str, field: str, *people: Person) -> str:
    """The open question about this number, given to these reviewers."""
    task = str(one("SELECT id FROM tasks WHERE version_id = %s AND field = %s AND state IN ('open', 'reviewer')", v, field))
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", task)
    for p in people:
        sql("INSERT INTO review_cases (task_id, staff_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", task, p.id)
    return task


def correct(p: Person, task: str, text: str = "1", field: str = "candidate_1", **more: Any) -> Any:
    body = {"field": field, "mark": "written" if text else "blank", "as_written": text, **WHY, **more}
    return p.web.post(f"/reviews/{task}/correction", json=body)


@pytest.fixture
def wrong() -> tuple[str, str, Person]:
    """As on the live run: AI was unsure about one candidate, and the reviewer chose blank where 1 was written. The other
    candidate, on which both models agreed, was then asked again."""
    v, p = form(), Person()
    read = votes(candidate_1=n(1), candidate_2=n(99), registered=n(500))
    with tx() as c:
        settle_ready(c, v, 1, read)
        settle.open_task(c, v, "number", "candidate_1", "doubt", generation=1)
        assert settle.settle_ai(c, v, 1, {f: x for f, x in read.items() if f != "candidate_1"})
    task = case(v, "candidate_1", p)
    assert p.decide(task, mark="blank").json() == {"settled": True}
    assert status(v) == "needs_people" and "candidate_2" in live(v)
    return v, task, p


def test_a_corrected_decision_counts_the_form_and_both_stay_on_record(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    listed = p.web.get("/staff/decisions").json()["items"]
    assert [(d["id"], d["mine"], d["in_tally"], [(x["field"], x["label"], x["mark"]) for x in d["numbers"]]) for d in listed] == [
        (task, True, False, [("candidate_1", "Candidate 1", "blank")])]
    before = sql("SELECT * FROM tasks WHERE id = %s", task), sql("SELECT * FROM review_cases WHERE task_id = %s", task)
    assert correct(p, task).json() == {"settled": True}
    assert (value(v), value(v, "candidate_2"), status(v), live(v)) == (1, 99, "people_confirmed", {})
    assert before == (sql("SELECT * FROM tasks WHERE id = %s", task), sql("SELECT * FROM review_cases WHERE task_id = %s", task))
    log = sql("SELECT action, detail FROM audit_log WHERE detail->>'version_id' = %s ORDER BY seq", v)
    changed = next(r["detail"] for r in log if r["action"] == "corrected")
    assert (changed["old"]["mark"], changed["new"]["value"], changed["reason"]) == ("blank", 1, WHY["reason"])
    assert {"decision_corrected", "check_withdrawn"} <= {r["action"] for r in log}
    assert [d["id"] for d in p.web.get("/staff/decisions").json()["items"]] != [task]
    assert correct(p, task, "2").json()["code"] == "decided_again"


def test_only_the_one_who_decided_or_an_admin(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    other, admin = Person(), Person("admin")
    assert other.web.get("/staff/decisions").json()["items"] == []
    assert (correct(other, task).status_code, other.web.get(f"/reviews/{task}/form").status_code) == (404, 404)
    assert correct(p, task, "").json()["code"] == "same_number" and correct(p, task, reason="short").status_code == 422
    assert correct(p, task, field="candidate_2").json()["code"] == "decided_again"
    assert [d["mine"] for d in admin.web.get("/staff/decisions", params={"form": form_of(v)}).json()["items"]] == [False]
    assert admin.web.get(f"/reviews/{task}/form").status_code == 200
    assert correct(admin, task).json() == {"settled": True} and value(v) == 1
    assert one("SELECT count(*) FROM audit_log WHERE action = 'decision_corrected' AND actor = 'reviewer' AND detail->>'version_id' = %s", v) == 1


def test_one_person_cannot_try_numbers_until_they_fit(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    assert correct(p, task, "7").json() == {"settled": True} and status(v) == "needs_people" and "candidate_2" in live(v)
    second = one("SELECT task_id FROM field_results WHERE version_id = %s AND field = 'candidate_1'", v)
    assert correct(p, second).json() == {"settled": False}  # now another reviewer must read the same
    assert correct(p, second, "3").json()["code"] == "already_decided"
    assert (value(v), status(v)) == (7, "needs_people")
    other = Person()
    assert other.decide(case(v, "candidate_1", other), mark="written", as_written="1").json() == {"settled": True}
    assert (value(v), status(v), live(v)) == (1, "people_confirmed", {})  # also what the first decision had reopened


def test_in_the_tally_the_votes_stay_until_two_reviewers_agree(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    correct(p, task)
    counted = one("SELECT task_id FROM field_results WHERE version_id = %s AND field = 'candidate_1'", v)
    assert correct(Person("admin"), counted, "2").json() == {"settled": False}
    assert (value(v), status(v)) == (1, "under_review")
    assert one("SELECT under_review FROM field_results WHERE version_id = %s AND field = 'candidate_1'", v)


@pytest.mark.parametrize("what", ["another number", "a flag", "a mark"])
def test_new_evidence_keeps_a_reopened_question(wrong: tuple[str, str, Person], what: str) -> None:
    v, task, p = wrong
    question = str(one("SELECT id FROM tasks WHERE version_id = %s AND field = 'candidate_2' AND state = 'open'", v))
    if what == "a mark":
        with tx() as c:
            settle.open_task(c, v, "number", "candidate_2", "report")
    else:
        helper = one("INSERT INTO helpers (cookie_sha) VALUES (%s) RETURNING id", question)
        sql("""INSERT INTO claims (task_id, helper_id, state, expires_at, answer, problem) VALUES (%s, %s, %s::claim_state, now(), %s::jsonb, %s)""",
            question, helper, *(("answered", '{"candidate_2": {"as_written": "98", "value": 98, "mark": "written"}}', None)
                                if what == "another number" else ("flagged", None, "wrong_row")))
    assert correct(p, task).json() == {"settled": True}
    assert "candidate_2" in live(v) and status(v) == "needs_people"


def test_a_question_that_was_open_before_stays(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    sql("UPDATE tasks SET created_at = created_at - interval '1 second' WHERE version_id = %s AND field = 'candidate_2'", v)
    correct(p, task)
    assert "candidate_2" in live(v) and status(v) == "needs_people"


def test_a_reviewer_who_marked_the_form_cannot_correct_it(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    assert p.web.post("/reports", json={"version_id": v, "problem": "wrong_number", "field": "candidate_2"}).status_code == 200
    assert correct(p, task).json()["code"] == "your_own_report" and value(v) is None


def test_two_corrections_at_the_same_moment_take_effect_once(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    admin, start = Person("admin"), threading.Barrier(2)

    def go(who: Person, text: str) -> Row:
        start.wait()
        return dict(correct(who, task, text).json())

    with ThreadPoolExecutor(2) as both:
        done = list(both.map(go, (p, admin), ("1", "2")))
    assert sorted(d.get("code", "saved") for d in done) == ["decided_again", "saved"]
    assert one("SELECT count(*) FROM corrections WHERE version_id = %s", v) == 1


def test_a_huge_number_does_not_open_the_whole_form_to_one_reviewer(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    other = Person()
    assert correct(p, task, "90000").json() == {"settled": True}
    while numbers := live(v).keys() - {"whole_form"}:  # the others say that they read the same as AI
        field = min(numbers)
        ours = one("SELECT as_written FROM field_results WHERE version_id = %s AND field = %s", v, field)
        assert other.decide(case(v, field, other), mark="written", as_written=ours).json() == {"settled": True}
    shown = {r["field"]: r["as_written"] for r in sql("SELECT field, as_written FROM field_results WHERE version_id = %s", v)}
    everything = {f: {"mark": "written", "as_written": x} for f, x in shown.items()}
    question = case(v, "whole_form", p)
    assert p.decide(question, fields=everything).json() == {"settled": False}, "one person alone may not type every number"


def test_nor_does_a_whole_form_question_that_came_another_way(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    shown = {r["field"]: r["as_written"] for r in sql("SELECT field, as_written FROM field_results WHERE version_id = %s", v)}
    assert correct(p, task).json() == {"settled": True}
    with tx() as c:
        settle.open_task(c, v, "whole_form", "whole_form", "doubt")  # as after volunteers' flags
    everything = {f: {"mark": "written", "as_written": x or "1"} for f, x in shown.items()}
    question = case(v, "whole_form", p)
    assert p.decide(question, fields=everything).json() == {"settled": False}
    assert Person().web.post("/reviews/next").status_code == 200, "another reviewer gets it"


def test_not_while_ai_reads_and_not_by_someone_suspended_meanwhile(wrong: tuple[str, str, Person]) -> None:
    v, task, p = wrong
    sql("UPDATE form_versions SET votes_status = 'preprocessed' WHERE id = %s", v)
    assert correct(p, task).json()["code"] == "still_reading"
    sql("UPDATE form_versions SET votes_status = 'needs_people' WHERE id = %s", v)
    sql("UPDATE staff SET suspended = true WHERE id = %s", p.id)
    assert correct(p, task).status_code == 401
