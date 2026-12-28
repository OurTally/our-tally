"""Test numbers that two staff read on the paper of an earlier election."""
import uuid

import pytest
from crowd_kit import VALUES, Phone, clean, form, make, one, settled_form, sql

from app import checked_numbers
from app.db import tx

__all__ = ["clean"]


def staff() -> str:
    handle = f"reader-{uuid.uuid4().hex[:8]}"
    sql("INSERT INTO staff (handle, role) VALUES (%s, 'reviewer')", handle)
    return handle


def close(v: str) -> str:
    """The election of this form is over. Returns the hash of the form's file."""
    sql("UPDATE elections e SET status = 'closed' FROM forms f WHERE f.election_id = e.id AND f.current_version_id = %s", v)
    return str(one("SELECT sha256 FROM form_versions WHERE id = %s", v))


def load(*lines: str) -> tuple[int, int]:
    with tx() as c:
        return checked_numbers.load(c, "\n".join([",".join(checked_numbers.COLUMNS), *lines, ""]).encode())


def test_numbers_read_by_two_staff_let_the_first_volunteers_in() -> None:
    v, a, b = settled_form(), staff(), staff()
    sha = close(v)
    assert v not in make(), "that two AI models agree proves nothing"
    lines = [f"{sha},{f},{VALUES[f]},written,{a},{b}" for f in ("candidate_1", "candidate_2", "total", "valid", "registered")]
    assert load(*lines) == (5, 1)
    assert load(*lines) == (0, 0), "the same file again changes nothing"
    assert make()[v] == {"candidate_1", "candidate_2", "total", "valid", "registered"}
    assert v in make(), "the hourly round keeps them"
    p = Phone(trusted=False)
    for _ in range(5):
        claim = p.next()["claim_id"]
        field = one("SELECT t.field FROM tasks t JOIN claims k ON k.task_id = t.id WHERE k.id = %s", claim)
        assert p.web.post(f"/claims/{claim}/answer", json={"mark": "written", "as_written": str(VALUES[field])}).status_code == 200
    assert one("SELECT trusted FROM helpers WHERE id = %s", p.id)
    logged = sql("SELECT actor, detail FROM audit_log WHERE action = 'checked_numbers_loaded' ORDER BY seq DESC LIMIT 1")[0]
    assert logged["actor"] == "command line" and (logged["detail"]["numbers"], logged["detail"]["forms"]) == (5, 1)
    assert set(logged["detail"]) == {"numbers", "forms", "sha256_of_file", "salt"}, "never which numbers"


def test_a_form_that_was_never_settled_can_be_used() -> None:
    v = form()
    sql("""UPDATE form_versions SET prep = prep || '{"gate": true}' WHERE id = %s""", v)
    load(f"{close(v)},candidate_1,70,written,{staff()},{staff()}")
    assert make()[v] == {"candidate_1"}


def test_a_later_decision_against_the_number_ends_the_test() -> None:
    v = settled_form()
    load(f"{close(v)},total,230,written,{staff()},{staff()}")
    assert "total" in make()[v]
    with tx() as c:
        c.execute("ALTER TABLE field_results DISABLE TRIGGER evidence_fits")
        c.execute("UPDATE field_results SET value = 231 WHERE version_id = %s AND field = 'total'", (v,))
        c.execute("ALTER TABLE field_results ENABLE TRIGGER evidence_fits")
    assert v not in make()


@pytest.mark.parametrize(("line", "why"), [
    ("{sha},total,231,written,{a},{b}", "settled as another number"),
    ("{sha},total,,blank,{a},{b}", "settled as another number"),
    ("{sha},total,230,written,{a},{a}", "two different people"),
    ("{sha},total,230,written,{a},nobody", "not a member of staff"),
    ("{sha},total,230,written,{a}", "columns"),
    ("{sha},total,,written,{a},{b}", "written with a value"),
    ("{sha},total,0,blank,{a},{b}", "blank without one"),
    ("{sha},total,2 30,written,{a},{b}", "not a number"),
    ("{sha},candidate_9,1,written,{a},{b}", "no number called"),
    ("{other},total,230,written,{a},{b}", "no station form uses this file"),
])
def test_one_bad_line_refuses_the_whole_file(line: str, why: str) -> None:
    v = settled_form()
    known = {"sha": close(v), "other": "0" * 64, "a": staff(), "b": staff()}
    good = "{sha},valid,230,written,{a},{b}".format(**known)
    with pytest.raises(ValueError, match=f"line 3: .*{why}"):
        load(good, line.format(**known))
    assert one("SELECT count(*) FROM checked_numbers WHERE version_id = %s", v) == 0


def test_forms_of_an_open_election_are_refused() -> None:
    v = settled_form()
    sha = one("SELECT sha256 FROM form_versions WHERE id = %s", v)
    with pytest.raises(ValueError, match="earlier, closed election"):
        load(f"{sha},total,230,written,{staff()},{staff()}")


def test_a_loaded_number_cannot_be_replaced() -> None:
    v = form()
    sql("""UPDATE form_versions SET prep = prep || '{"gate": true}' WHERE id = %s""", v)
    sha = close(v)
    load(f"{sha},candidate_1,70,written,{staff()},{staff()}")
    with pytest.raises(ValueError, match="loaded before as another number"):
        load(f"{sha},candidate_1,1,written,{staff()},{staff()}")
