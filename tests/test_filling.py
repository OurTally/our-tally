"""Votes that our copy does not show, taken from IEBC's ward or constituency form: only what is lost, never against what we see."""
from typing import Any

import pytest
from derived_kit import Ward, row
from psycopg.errors import CheckViolation
from psycopg.types.json import Jsonb
from settle_kit import n, read_by, report, result, reviewer, tally, tasks, value, version, votes

from app import settle
from app.checks import NOT_READ, Value
from app.db import tx
from app.settling.filling import fill, fill_all

CUT = ["candidate_1", "candidate_2", "total"]


def digits(text: str) -> Value:
    return Value(text, int(text), "written")


SEEN = votes(candidate_1=digits("06"), candidate_2=digits("04"), total=digits("10"))


def waiting(ward: Ward, seen: dict[str, Value] = SEEN, cut: list[str] = CUT, asked: tuple[str, ...] = ("whole_form",), **settled: Value) -> str:
    """The second station's form, read by two models, with people asked about `asked`."""
    v = ward.versions[1]
    with tx() as c:
        c.execute("UPDATE form_versions SET prep = %s WHERE id = %s", (Jsonb({"gate": True, "empty_boxes": [], "cut_off": cut}), v))
        for model in ("one", "two"):
            read_by(c, v, 1, model, seen)
        settle.advance(c, v, 1, "preprocessed")
        for f in asked:
            settle.open_task(c, v, "whole_form" if f == "whole_form" else "number", f, "doubt")
        if settled:
            assert settle.settle_ai(c, v, 1, settled)
    return v


def after(ward: Ward, v: str, rows: Any = None) -> tuple[str, int | None, int | None]:
    ward.read(rows or ward.rows())
    fill_all(ward.b)
    return version(v)["votes_status"], value(v, "candidate_1"), value(v, "candidate_2")


@pytest.fixture
def ward() -> Ward:
    return Ward(settled=1)


def test_a_cut_form_is_filled_and_says_so(ward: Ward) -> None:
    v = waiting(ward)
    assert after(ward, v) == ("people_confirmed", 60, 40) and tally(ward) == 120
    assert version(v)["flags"] == ["filled_from_b"] and not tasks(v) and not tasks(v, "reviewer")
    by = {f: (result(v, f) or {})["settled_by"] for f in ("candidate_1", "total", "valid", "rejected", "objected")}
    assert by == {"candidate_1": "iebc", "total": "iebc", "valid": "ai", "rejected": "ai", "objected": "ai"}
    assert ward.compared()[ward.codes[1]] == ("filled_in", []) and not ward.confirmed(), "it is no proof that IEBC added up rightly"


@pytest.mark.parametrize(("seen", "why"), [
    (SEEN | {"candidate_1": digits("07")}, "a digit we see is another one"),
    (SEEN | {"valid": n(99)}, "the valid votes on the paper are others"),
    (SEEN | {"valid": NOT_READ}, "nothing ties the two papers together"),
])
def test_never_against_what_our_copy_shows(ward: Ward, seen: dict[str, Value], why: str) -> None:
    assert after(ward, waiting(ward, seen)) == ("needs_people", None, None), why


def test_never_from_a_table_that_does_not_add_up(ward: Ward) -> None:
    v = waiting(ward)
    rows = [*ward.rows()[:2], ("total", row(400, 121, 80, 200, 6))]
    assert after(ward, v, rows) == ("needs_people", None, None) and "filled_from_b" not in version(v)["flags"]


@pytest.mark.parametrize(("others_saw", "filled"), [(60, True), (66, False)])
def test_an_unclear_number_needs_a_reading_that_saw_it(ward: Ward, others_saw: int, filled: bool) -> None:
    seen = votes(candidate_1=n(others_saw))
    v = waiting(ward, seen, [], ("candidate_1",), **{f: x for f, x in seen.items() if f != "candidate_1"})
    assert after(ward, v)[0] == ("people_confirmed" if filled else "needs_people")
    assert value(v, "candidate_1") == (60 if filled else None)


def test_a_marked_number_stays_with_people(ward: Ward) -> None:
    v = waiting(ward, asked=("candidate_1", "candidate_2", "total"))
    report(v, "candidate_1")
    assert after(ward, v)[0] == "needs_people" and value(v, "candidate_1") is None


def test_the_label_goes_when_a_reviewer_has_read_those_numbers(ward: Ward) -> None:
    v = waiting(ward)
    after(ward, v)
    for f, x in (("candidate_1", 60), ("candidate_2", 40), ("total", 100)):
        assert version(v)["flags"] == ["filled_from_b"]
        reviewer(v, f, n(x))
    assert version(v)["flags"] == [] and ward.compared()[ward.codes[1]] == ("matches", [])


def test_tallying_again_forgets_what_was_filled_in(ward: Ward) -> None:
    v = waiting(ward)
    after(ward, v)
    with tx() as c:
        settle.reprocess(c, v, "test")
    assert value(v, "candidate_1") is None and version(v)["flags"] == [] and not fill(v)


def test_the_database_refuses_a_number_that_is_not_on_the_b_form(ward: Ward) -> None:
    v = waiting(ward)
    ward.read(ward.rows())
    with pytest.raises(CheckViolation), tx() as c:
        c.execute("""INSERT INTO field_results (version_id, field, as_written, value, mark, settled_by, from_version)
                     VALUES (%s, 'candidate_1', '61', 61, 'written', 'iebc', %s)""", (v, ward.b))
