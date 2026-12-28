"""Comparing a ward (B) form with our own station forms."""

import pytest
from derived_kit import DASH, Ward, row, ward
from settle_kit import (
    n,
    people,
    reviewer,
    settle_ai,
    tally,
    tasks,
    value,
    version,
    votes,
)

from app import derived, settle
from app.checks import Value
from app.db import tx

__all__ = ["ward"]


def test_a_ward_form_that_matches_is_confirmed(ward: Ward) -> None:
    assert not ward.confirmed(), "nothing read yet"
    assert ward.read(ward.rows()) == []
    assert ward.compared() == {code: ("matches", []) for code in ward.codes}
    assert ward.confirmed()


def test_a_difference_asks_people_and_never_changes_our_number(ward: Ward) -> None:
    ward.read(ward.rows(row(200, 70, 30, 100, 3)))
    a = ward.versions[0]
    assert ward.compared()[ward.codes[0]] == ("differs", ["candidate_1", "candidate_2"])
    assert {f: t["reason"] for f, t in tasks(a).items()} == dict.fromkeys(("candidate_1", "candidate_2"), "derived_mismatch")
    assert (version(a)["votes_status"], value(a, "candidate_1"), tally(ward)) == ("under_review", 60, 120)
    people(a, "candidate_1", n(60))
    people(a, "candidate_2", n(40))
    assert (version(a)["votes_status"], tasks(a)) == ("people_confirmed", {}), "it stands, and is not asked again"
    assert ward.compared()[ward.codes[0]][0] == "differs"
    assert not ward.confirmed()


def test_correcting_our_reading_makes_the_row_match(ward: Ward) -> None:
    ward.read(ward.rows(row(200, 70, 30, 100, 3)))
    people(ward.versions[0], "candidate_1", n(70))
    people(ward.versions[0], "candidate_2", n(30))
    assert ward.compared()[ward.codes[0]] == ("matches", [])


def test_rejected_votes_taken_out_of_the_valid_votes_are_no_difference() -> None:
    """Our form says 103 valid votes, 3 rejected among them; the ward form counts 100, as IEBC does."""
    ward = Ward(settled=1)
    with tx() as c:
        assert settle_ai(c, ward.versions[1], 1, votes(total=n(103), valid=n(103)))
    ward.read(ward.rows())
    assert ward.compared()[ward.codes[1]] == ("matches", []) and version(ward.versions[1])["flags"] == ["total_includes_rejected"]
    ward.read([ward.rows()[0], (ward.codes[1], row(200, 60, 40, 101, 3)), ward.rows()[2]])
    assert ward.compared()[ward.codes[1]] == ("differs", ["valid"])


def test_valid_votes_written_in_only_one_of_the_two_boxes_are_no_difference() -> None:
    ward = Ward(settled=1)
    with tx() as c:
        c.execute("""UPDATE form_versions SET prep = prep || '{"empty_boxes": ["valid"]}' WHERE id = %s""", (ward.versions[1],))
        assert settle_ai(c, ward.versions[1], 1, votes(valid=Value("", None, "blank")))
    ward.read(ward.rows())
    assert ward.compared()[ward.codes[1]] == ("matches", [])
    ward.read([ward.rows()[0], (ward.codes[1], row(200, 60, 40, 101, 3)), ward.rows()[2]])
    assert ward.compared()[ward.codes[1]] == ("differs", ["valid"])


def test_a_dash_means_none_but_stays_a_dash(ward: Ward) -> None:
    ward.read(ward.rows(row(rejected=DASH)))
    assert ward.compared()[ward.codes[0]] == ("differs", ["rejected"]), "ours is 3"
    reviewer(ward.versions[0], "rejected", n(0))
    assert ward.compared()[ward.codes[0]] == ("matches", [])
    reviewer(ward.versions[0], "rejected", Value("", None, "blank"))
    assert ward.compared()[ward.codes[0]] == ("matches", []), "neither has a number"
    ward.read(ward.rows(row(rejected=n(0))))
    assert ward.compared()[ward.codes[0]] == ("differs", ["rejected"]), "a blank is not a zero"
    ward.read(ward.rows(row(rejected=DASH)))
    with tx() as c:
        stored = c.execute("SELECT cells->'rejected' AS x FROM derived_rows WHERE version_id = %s AND row_code = %s",
                           (ward.b, ward.codes[0])).fetchone()  # fmt: skip
    assert stored and stored["x"] == {"as_written": "-", "value": None, "mark": "dash_only"}


def test_missing_extra_and_unsettled_rows() -> None:
    ward = Ward(settled=1)
    ward.read([(ward.codes[1], row()), ("004019009499901", row()), ("total", row(400, 120, 80, 200, 6))])
    assert ward.compared() == {
        ward.codes[0]: ("differs", ["row_missing"]),
        ward.codes[1]: ("not_settled_yet", []),
        "004019009499901": ("station_not_listed", []),
    }
    assert tasks(ward.versions[0]) == {}
    with tx() as c:
        assert settle_ai(c, ward.versions[1], 1, votes())
    assert ward.compared()[ward.codes[1]] == ("matches", []), "settling refreshes the comparison"


def test_an_unreadable_cell_is_neither_a_match_nor_a_difference(ward: Ward) -> None:
    assert ward.read(ward.rows(row(rejected=Value("", None, "unreadable")))) == ["rejected: column_totals_differ"]
    assert ward.compared()[ward.codes[0]] == ("not_settled_yet", [])
    assert tasks(ward.versions[0]) == {}


def test_sums_and_repeated_rows_are_reported(ward: Ward) -> None:
    assert ward.read(ward.rows()[:2]) == ["total: column_totals_missing"]
    assert not ward.confirmed()
    assert ward.read(ward.rows(row(200, 60, 40, 101, 3))) == [
        f"{ward.codes[0]}: row_sums_differ", "valid: column_totals_differ"]  # fmt: skip
    found = ward.read([(ward.codes[0], row()), *ward.rows()])
    assert f"{ward.codes[0]}: row_repeated" in found
    assert set(ward.compared()) == {ward.codes[0], ward.codes[0] + "#2", ward.codes[1]}
    assert not ward.confirmed()


def test_a_replaced_or_rejected_station_form_is_no_longer_a_match(ward: Ward) -> None:
    ward.read(ward.rows())
    with tx() as c:
        new = ward.publish(c, ward.forms[0])
        settle.reject_version(c, ward.versions[1], "a photo of a table", "reviewer")
    assert ward.compared() == {ward.codes[0]: ("not_settled_yet", []), ward.codes[1]: ("station_form_missing", [])}
    assert not ward.confirmed()
    with tx() as c:
        assert settle_ai(c, new, 1, votes())
    assert ward.compared()[ward.codes[0]] == ("matches", [])


def test_a_replaced_ward_form_is_dropped(ward: Ward) -> None:
    ward.read(ward.rows())
    with tx() as c:
        ward.publish(c, ward.b_form)
    assert ward.compared() == {}
    assert ward.read(ward.rows()) == ["form: replaced"]
    assert not ward.confirmed()


def test_only_ward_forms_are_compared(ward: Ward) -> None:
    with pytest.raises(ValueError, match="not a B form"), tx() as c:
        derived.compare_form(c, ward.versions[0])


def test_only_the_same_difference_is_not_asked_again(ward: Ward) -> None:
    a = ward.versions[0]
    ward.read(ward.rows(row(200, 70, 30, 100, 3)))
    people(a, "candidate_1", n(60))
    people(a, "candidate_2", n(40))
    with tx() as c:
        ward.b = ward.publish(c, ward.b_form)
    ward.read(ward.rows(row(200, 70, 30, 100, 3)))
    assert tasks(a) == {}, "a new file that prints the same numbers"
    with tx() as c:
        ward.b = ward.publish(c, ward.b_form)
    ward.read(ward.rows(row(200, 90, 10, 100, 3)))
    assert set(tasks(a)) == {"candidate_1", "candidate_2"}, "a different difference"


def test_a_change_of_our_number_is_compared_afresh(ward: Ward) -> None:
    a = ward.versions[0]
    ward.read(ward.rows(row(rejected=n(9))))
    people(a, "rejected", n(3))
    assert tasks(a) == {}
    reviewer(a, "rejected", n(4))
    assert ward.compared()[ward.codes[0]] == ("differs", ["rejected"])
    assert tasks(a) == {}, "a reviewer decided 4 on the same day, so a reviewer looks once at 4 against 9"
    assert set(tasks(a, "reviewer")) == {"rejected"}


def test_a_reprocessed_ward_form_is_confirmed_only_by_a_complete_new_reading(ward: Ward) -> None:
    ward.read(ward.rows())
    with tx() as c:
        settle.reprocess(c, ward.b, "r")
    reviewer(ward.versions[0], "rejected", n(3))
    assert (ward.compared(), ward.confirmed()) == ({}, False)
    with tx() as c:
        derived.store_rows(c, ward.b, ward.rows())
    reviewer(ward.versions[0], "rejected", n(3))
    assert set(ward.compared()) == {ward.codes[0]}
    assert not ward.confirmed(), "one matching station is not the whole ward"
    with tx() as c:
        derived.compare_form(c, ward.b)
    assert ward.confirmed()


def test_a_blank_cell_is_not_a_zero(ward: Ward) -> None:
    ward.read(ward.rows(row(candidate_2=Value("", None, "blank"))))
    assert ward.compared()[ward.codes[0]] == ("differs", ["candidate_2"])
    assert not ward.confirmed()


def test_a_restored_ward_form_is_compared_again(ward: Ward) -> None:
    ward.read(ward.rows())
    with tx() as c:
        settle.reject_version(c, ward.b, "wrong form", "reviewer")
        assert settle.restore_version(c, ward.b, "r")
    assert ward.compared() == {code: ("matches", []) for code in ward.codes}
    assert set(tasks(ward.b, "reviewer")) == {"whole_form"}


@pytest.mark.parametrize("still", [False, True])
def test_a_form_read_again_is_asked_about_only_what_still_differs(ward: Ward, still: bool) -> None:
    ward.read(ward.rows(row(200, 70, 30, 100, 3)))
    a = ward.versions[0]
    assert set(tasks(a)) == {"candidate_1", "candidate_2"}
    with tx() as c:
        generation = settle.reprocess(c, a, "test")
        new = votes() if still else votes(candidate_1=n(70), candidate_2=n(30))
        assert settle_ai(c, a, generation, new)
    assert set(tasks(a)) == ({"candidate_1", "candidate_2"} if still else set())
    assert version(a)["votes_status"] == ("under_review" if still else "ai_agreed")
