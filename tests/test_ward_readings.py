"""Reading ward and constituency forms."""
from typing import Any

import pytest
from worker_kit import (
    ONE,
    STRONG,
    TWO,
    Models,
    Place,
    both_steps,
    models,
    one,
    place,
)

from app.checks import Value
from app.db import Row, tx
from app.workers import first_pass, prompts, second_pass, tables

__all__ = ["models", "place"]


def table(code: str, *, votes: list[str | None], valid: str = "60") -> Row:
    cells = {"registered": "200", "votes": votes, "valid": valid, "rejected": "0"}
    return {"rows": [{"code": code, **cells}], "total": cells}


def test_a_b_form_is_stored_when_two_models_agree_and_it_adds_up(place: Place, models: Models) -> None:
    version = place.ready("36B")
    models.answers = {ONE: [table(place.code, votes=["60", "0"])], TWO: [table(place.code, votes=["60", "-"])]}
    first_pass.step(version, 1)
    with tx() as c:
        rows = {r["row_code"]: r["cells"] for r in c.execute("SELECT * FROM derived_rows WHERE version_id = %s", (version,))}
        compared = one(c, "SELECT result::text FROM comparisons WHERE version_id = %s", version)["result"]
    assert set(rows) == {place.code, "total"} and compared == "station_form_missing"
    assert rows[place.code]["candidate_2"] == {"as_written": "-", "value": None, "mark": "dash_only"}


def second(version: str) -> tuple[dict[str, Row], Row]:
    """After both passes: the rows saved, and the version."""
    both_steps(version)
    second_pass.step(version, 1)
    with tx() as c:
        rows = {r["row_code"]: r["cells"] for r in c.execute("SELECT * FROM derived_rows WHERE version_id = %s", (version,))}
        return rows, one(c, "SELECT * FROM form_versions WHERE id = %s", version)


@pytest.mark.parametrize(("votes", "flags"), [(["50", "-"], ["row_sums_differ"]), (["60", "?"], ["row_sums_differ", "column_totals_differ"]),
                                              (["60", ""], ["row_sums_differ", "column_totals_differ"])])
def test_a_faulty_b_form_is_read_again_and_then_saved_with_its_faults(place: Place, models: Models, votes: Any, flags: Any) -> None:
    version = place.ready("36B", pages=2)
    models.answers = {m: [table(place.code, votes=votes)] for m in (ONE, TWO, STRONG)}
    first_pass.step(version, 1)
    with tx() as c:
        assert one(c, "SELECT count(*) AS n FROM derived_rows WHERE version_id = %s", version)["n"] == 0
    rows, v = second(version)
    assert STRONG in {b["model"] for b in models.asked}
    assert v["flags"] == [*flags, "several_pages"] and v["failed_reason"] is None
    marks = {"-": "dash_only", "?": "unreadable", "": "blank"}
    assert rows[place.code]["candidate_2"]["mark"] == marks[votes[1]] and rows[place.code]["candidate_2"]["value"] is None


@pytest.mark.parametrize(("valid", "saved"), [("60", True), ("50", False)])
def test_a_table_whose_end_was_not_seen_is_saved_only_when_it_adds_up(place: Place, models: Models, valid: str, saved: bool) -> None:
    """Else a lost page would look like polling stations that IEBC left out."""
    version = place.ready("36B", end_unseen=True)
    models.answers = {m: [table(place.code, votes=["60", "0"], valid=valid)] for m in (ONE, TWO, STRONG)}
    rows, v = second(version)
    assert bool(rows) == saved and bool(v["failed_reason"]) != saved


@pytest.mark.parametrize("answers", [["60", "50", "40"], ["60", "50", None]])
def test_a_b_form_the_models_read_differently_goes_to_a_reviewer(place: Place, models: Models, answers: list[str | None]) -> None:
    version = place.ready("36B")
    models.answers = {m: ["no json" if a is None else table(place.code, votes=[a, "-"], valid=a)]
                      for m, a in zip((ONE, TWO, STRONG), answers, strict=True)}
    rows, v = second(version)
    assert rows == {} and v["failed_reason"]
    with tx() as c:
        assert one(c, "SELECT state, field FROM tasks WHERE version_id = %s", version) == {"state": "reviewer", "field": "whole_form"}


def test_a_cell_only_one_model_could_read_stays_unreadable_or_waits() -> None:
    read, unread = ([("total", {"a": prompts.value(x)})] for x in ("5", "?"))
    assert tables.same_table(read, unread) is None and not tables.contradict(read, unread)
    assert tables.same_table(unread, unread) == unread


def test_a_blank_and_a_written_zero_are_different() -> None:
    zero, blank = [("total", {"a": Value("0", 0, "written")})], [("total", {"a": Value("", None, "blank")})]
    assert tables.same_table(zero, blank) is None and tables.same_table(blank, zero) is None


def test_values_compare_by_number_and_mark() -> None:
    assert tables.same_table([("total", {"a": Value("0", 0, "written")})], [("total", {"a": Value("-", None, "dash_only")})])
