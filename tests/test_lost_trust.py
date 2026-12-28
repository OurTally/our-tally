"""What volunteers settled is asked again when one of them is no longer trusted."""
from typing import Any

import pytest
from crowd_kit import Phone, ask, clean, form, known_items, one, result, settled_form, sql, state
from staff_kit import Person

from app import suspend, upkeep
from app.db import Row, tx

__all__ = ["clean"]


def fail_a_known_item(p: Phone) -> None:
    known_items(1)
    sql("UPDATE helpers SET known_right = 0 WHERE id = %s", p.id)  # so the next one is a known item
    claim = p.next()
    assert one("SELECT reason FROM tasks JOIN claims ON task_id = tasks.id WHERE claims.id = %s", claim["claim_id"]) == "known"
    assert p.answer(claim, "777").json() == {"received": True}
    assert not one("SELECT trusted FROM helpers WHERE id = %s", p.id)


def live(v: str) -> list[Row]:
    return sql("SELECT kind, field, state::text FROM tasks WHERE version_id = %s AND state IN ('open', 'reviewer') ORDER BY field", v)


def everything(v: str) -> Any:
    return [sql(f"SELECT * FROM {t} WHERE version_id = %s ORDER BY 1, 2", v) for t in ("tasks", "field_results", "proposed_results")]


@pytest.mark.parametrize("how", ["known items", "suspended"])
def test_a_wrong_number_is_read_again_when_one_of_the_group_is_caught(how: str) -> None:
    v = form()
    t, group = ask(v), [Phone() for _ in range(3)]
    for p in group:
        p.do("999")
    assert state(t) == "agreed"
    if how == "suspended":
        admin = Person("admin")
        reply = admin.web.patch(f"/admin/people/{group[0].id}", json={"suspended": True, "reason": "made up numbers"}).json()
        assert [r["version_id"] for r in reply["recheck"]] == [v]
    else:
        fail_a_known_item(group[0])
        upkeep.check_again(0)
    row = result(v)
    assert row and row["value"] == 999 and row["under_review"]
    assert live(v) == [{"kind": "number", "field": "candidate_1", "state": "open"}]
    upkeep.check_again(0)
    fail_a_known_item(group[1])  # the same number is not opened twice
    upkeep.check_again(0)
    assert len(live(v)) == 1
    for _ in range(3):
        Phone().do("45")
    row = result(v)
    assert row and row["value"] == 45 and not row["under_review"]
    before = everything(v)
    fail_a_known_item(group[2])  # the number does not rest on this group any more
    upkeep.check_again(0)
    assert everything(v) == before and not one("SELECT count(*) FROM helpers WHERE recheck_due")


def test_the_votes_stay_in_the_tally_while_they_are_read_again() -> None:
    v = settled_form()
    ask(v)
    group = [Phone() for _ in range(3)]
    for p in group:
        p.do("30")
    assert one("SELECT votes_status::text FROM form_versions WHERE id = %s", v) == "people_confirmed"
    fail_a_known_item(group[0])
    upkeep.check_again(0)
    assert one("SELECT votes_status::text FROM form_versions WHERE id = %s", v) == "under_review"
    under = sql("SELECT field, value FROM field_results WHERE version_id = %s AND under_review", v)
    assert under == [{"field": "candidate_1", "value": 30}]


def test_someone_who_decided_nothing_changes_nothing() -> None:
    v = form()
    ask(v)
    alone = Phone()
    alone.do("999")  # so X goes up, and the others agree without this answer
    while live(v):
        Phone().do("45")
    before = everything(v)
    fail_a_known_item(alone)
    upkeep.check_again(0)
    assert everything(v) == before and not one("SELECT recheck_due FROM helpers WHERE id = %s", alone.id)


def test_enough_other_answers_keep_the_number() -> None:
    v = form()
    t, extra, people = ask(v), Phone(), [Phone() for _ in range(3)]
    for p in people:
        p.do("45")
    extra.next()  # starts a visit
    sql("""INSERT INTO claims (task_id, helper_id, session_id, state, expires_at, answer, network_sha, counts, answered_at)
           SELECT k.task_id, s.helper_id, s.id, 'answered', now(), k.answer, 'another network', true, now()
           FROM helper_sessions s, claims k WHERE s.helper_id = %s AND k.task_id = %s LIMIT 1""", extra.id, t)
    fail_a_known_item(people[0])
    upkeep.check_again(0)
    assert live(v) == []
    fail_a_known_item(people[1])  # now two are left
    upkeep.check_again(0)
    assert len(live(v)) == 1


def test_a_reviewers_decision_is_never_opened_again() -> None:
    """The group settled a whole form, and then a reviewer decided one of its numbers."""
    v = form()
    ask(v, "whole_form", "whole_form")
    group = [Phone() for _ in range(3)]
    numbers = {"candidate_1": 45, "candidate_2": 55, "total": 100, "registered": 500, "rejected": 0, "objected": 0, "disputed": 0, "valid": 100}
    fields = {f: {"mark": "written", "as_written": str(n)} for f, n in numbers.items()}
    for p in group:
        assert p.web.post(f"/claims/{p.next()['claim_id']}/answer", json={"fields": fields}).json() == {"received": True}
    t = ask(v, field="registered")
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    reviewer = Person()
    assert reviewer.web.post("/reviews/next").json() == {"id": t}
    decision = {"mark": "written", "as_written": "500", "reason": "read on the photo"}
    assert reviewer.web.post(f"/reviews/{t}/decision", json=decision).json() == {"settled": True}
    decided = sql("SELECT * FROM field_results WHERE version_id = %s AND field = 'registered'", v)
    assert decided[0]["settled_by"] == "reviewer"
    fail_a_known_item(group[0])
    upkeep.check_again(0)
    assert {(x["kind"], x["field"]) for x in live(v)} == {("number", f) for f in numbers if f != "registered"}
    assert sql("SELECT * FROM field_results WHERE version_id = %s AND field = 'registered'", v) == decided


def test_a_plain_check_of_the_number_becomes_a_doubt() -> None:
    v = settled_form()
    ask(v)
    group = [Phone() for _ in range(3)]
    for p in group:
        p.do("30")
    ask(v, reason="audit")
    fail_a_known_item(group[0])
    upkeep.check_again(0)
    upkeep.check_again(0)
    assert sql("SELECT reason, disputed FROM tasks WHERE version_id = %s AND state = 'open'", v) == [{"reason": "audit", "disputed": True}]
    assert one("SELECT under_review FROM field_results WHERE version_id = %s AND field = 'candidate_1'", v)


def test_a_long_list_is_opened_in_small_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    group, versions = [Phone() for _ in range(3)], [form() for _ in range(3)]
    for v in versions:
        ask(v)
        for p in group:
            p.do("999")
    monkeypatch.setattr(suspend, "BATCH", 1)
    fail_a_known_item(group[0])
    opened = []
    for _ in range(4):
        with tx() as c:
            assert suspend.check_next(c)
        opened.append(sum(len(live(v)) for v in versions))
    assert opened == [1, 2, 3, 3] and not one("SELECT count(*) FROM helpers WHERE recheck_due")
