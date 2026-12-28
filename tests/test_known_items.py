"""Known items: which numbers may test volunteers."""
import pytest
from crowd_kit import VALUES, Phone, ask, clean, make, one, printed_on_b, settled_form, sql, version

__all__ = ["clean"]


def test_known_items_need_independent_proof() -> None:
    only_ai, printed, reviewed = settled_form(), settled_form(), settled_form("reviewer")
    printed_on_b(printed, rejected=5)  # one cell that is not the same proves nothing
    items = make()
    assert only_ai not in items
    assert items[printed] == {"candidate_1", "candidate_2", "registered", "valid"}
    assert items[reviewed] == {f for f, n in VALUES.items() if n >= 10}, "never 000 or a single digit"
    assert make() == items  # running again adds nothing twice
    sql("UPDATE tasks SET state = 'cancelled' WHERE reason = 'known' AND version_id <> ALL(%s)", [printed, reviewed])  # from other tests
    p = Phone(trusted=False)
    ids = [p.next()["claim_id"]]
    task = sql("SELECT t.field, t.known_answer FROM tasks t JOIN claims k ON k.task_id = t.id WHERE k.id = %s", ids[0])[0]
    assert p.web.post(f"/claims/{ids[0]}/answer", json={"mark": "written", "as_written": f"0{VALUES[task['field']]}"}).status_code == 200
    assert one("SELECT known_right FROM helpers WHERE id = %s", p.id) == 1
    assert one("SELECT count(*) FROM audit_log WHERE action ILIKE '%known%' OR detail::text ILIKE '%known%'") == 0


def test_known_items_mix_sizes_and_leave_out_the_easy_ones() -> None:
    for _ in range(3):
        settled_form("reviewer")
    make(4)
    assert {r["n"] for r in sql("SELECT length((known_answer->field->>'value')) AS n FROM tasks WHERE reason = 'known' AND state = 'open'")} == {2, 3}
    assert one("SELECT count(*) FROM tasks WHERE reason = 'known' AND state = 'open'") == 4


@pytest.mark.parametrize("why", ["report", "task", "replaced", "changed", "proof"])
def test_known_items_are_retired(why: str) -> None:
    v = settled_form()
    b = printed_on_b(v)
    assert v in make()
    if why == "report":
        sql("INSERT INTO reports (version_id, problem, field, reporter_sha, network_sha) VALUES (%s, 'other', 'whole_form', 'x', 'n')", v)
    elif why == "task":
        ask(v, field="total", reason="doubt")
    elif why == "replaced":
        version(one("SELECT form_id FROM form_versions WHERE id = %s", v), f"newer {v}".encode())
    elif why == "changed":
        sql("""UPDATE tasks SET known_answer = jsonb_set(known_answer, ARRAY[field, 'value'], '77') WHERE version_id = %s AND reason = 'known'""", v)
    else:
        sql("DELETE FROM comparisons WHERE version_id = %s", b)
    assert v not in make()


def test_spot_checks_of_every_number_leave_the_known_items() -> None:
    """In a small election every form is in the random sample. Without items nobody becomes trusted, and the checks never end."""
    forms = [settled_form() for _ in range(2)]
    for v in forms:
        printed_on_b(v)
        for field in VALUES:
            ask(v, field=field, reason="audit")
    items = make()
    assert items[forms[0]] == items[forms[1]] == {"candidate_1", "candidate_2", "registered", "valid"}
    item = Phone(trusted=False).next()  # answers to an item say nothing about the check of the same number
    assert item and one("SELECT reason FROM tasks t JOIN claims k ON k.task_id = t.id WHERE k.id = %s", item["claim_id"]) == "known"
    assert one("SELECT count(*) FROM claims k JOIN tasks t ON t.id = k.task_id WHERE t.reason = 'audit' AND t.version_id = ANY(%s)", forms) == 0


@pytest.mark.parametrize("why", ["disputed", "reviewer", "differs", "flagged", "whole_form"])
def test_a_check_that_finds_something_ends_the_items(why: str) -> None:
    v = settled_form()
    printed_on_b(v)
    task = ask(v, field="candidate_2", reason="audit")
    assert v in make()
    if why == "disputed":
        sql("UPDATE tasks SET disputed = true WHERE id = %s", task)
    elif why == "reviewer":
        sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", task)
    elif why == "whole_form":
        sql("UPDATE tasks SET state = 'cancelled' WHERE id = %s", task)
        ask(v, kind="whole_form", field="whole_form", reason="audit")
    else:
        Phone().do(str(VALUES["candidate_2"]))
        assert v in make()  # the first one agrees
        p = Phone()
        p.do("280") if why == "differs" else p.flag(p.next(), "wrong_row")
    assert v not in make()


def test_a_reviewer_is_not_tested_on_their_own_decision() -> None:
    v = settled_form("reviewer")
    make()
    other, p = Phone(trusted=False), Phone(trusted=False)
    sql("""UPDATE staff SET seen_as = ARRAY[%s] WHERE id IN (SELECT d.staff_id FROM review_cases d JOIN tasks t ON t.id = d.task_id
           WHERE t.version_id = %s)""", p.id, v)
    assert p.next() is None and other.next()
    sql("UPDATE staff SET seen_as = '{}' WHERE seen_as @> ARRAY[%s]", p.id)
    assert p.next()
