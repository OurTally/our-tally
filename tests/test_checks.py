from dataclasses import FrozenInstanceError

import pytest

from app.checks import Mark, Value, agree, digit_may_be_lost, faults, problems

FIELDS = ["candidate_1", "candidate_2", "total", "registered", "rejected", "objected", "disputed", "valid"]


def n(value: int) -> Value:
    return Value(str(value), value, "written")


def no(mark: Mark = "blank") -> Value:
    return Value("", None, mark)


def form(**changes: Value) -> dict[str, Value]:
    good = dict(zip(FIELDS, map(n, (60, 40, 100, 200, 3, 0, 0, 100)), strict=True))
    return good | changes


def test_a_value_is_a_number_only_when_written() -> None:
    for mark in ("blank", "dash_only", "unreadable"):
        with pytest.raises(ValueError):
            Value("0", 0, mark)
    with pytest.raises(ValueError):
        Value("-1", -1, "written")
    with pytest.raises(FrozenInstanceError):
        n(1).value = 2  # type: ignore[misc]


def test_agree_compares_number_and_mark_not_spelling() -> None:
    a = form()
    assert agree(a, form(total=Value("0100", 100, "written")), FIELDS) == set()
    assert agree(a, form(total=n(101), rejected=no()), FIELDS) == {"total", "rejected"}
    assert agree(form(objected=n(0)), form(objected=no()), FIELDS) == {"objected"}, "blank is not zero"
    assert agree(form(objected=no()), form(objected=no("dash_only")), FIELDS) == set(), "both say: no number"
    for mark in ("blank", "dash_only"):
        assert agree(form(objected=no("unreadable")), form(objected=no(mark)), FIELDS) == {"objected"}
        assert agree(form(objected=n(4)), form(objected=no(mark)), FIELDS) == {"objected"}
    missing = form()
    del missing["valid"]
    assert agree(a, missing, FIELDS) == {"valid"}
    assert agree(missing, missing, FIELDS) == {"valid"}, "missing from both is not agreement"


def test_a_good_form_has_no_problems() -> None:
    assert problems(form(), 200, set()) == ([], [])


@pytest.mark.parametrize(("changes", "doubts"), [
    ({"total": n(110)}, ["total"]),
    ({"valid": n(110)}, ["valid"]),
    ({"candidate_1": n(61)}, ["candidate_1", "candidate_2"]),
    ({"total": n(110), "valid": n(120)}, ["candidate_1", "candidate_2", "total", "valid"]),
    ({"registered": n(5749)}, ["registered"]),
    ({"rejected": n(150)}, ["rejected"]),
    ({"candidate_1": no("unreadable")}, ["candidate_1"]),
    ({"candidate_1": Value("6O", None, "written")}, ["candidate_1", "candidate_2"]),
])  # fmt: skip
def test_doubts_name_the_fields_to_check(changes: dict[str, Value], doubts: list[str]) -> None:
    found, flags = problems(form(**changes), 200, set())
    assert found == doubts
    assert not {"sums_differ", "over_register", "differs_from_register"}.intersection(flags)


def test_blank_total_is_a_flag_only_when_the_ink_check_agrees() -> None:
    blank = form(total=no())
    assert problems(blank, 200, {"total"}) == ([], ["total_left_blank"])
    assert problems(blank, 200, set()) == (["total"], [])
    assert problems(form(), 200, {"total"}) == (["total"], []), "both models filled in an empty box"
    assert problems(form(total=n(0), candidate_1=n(0), candidate_2=n(0), valid=n(0)), 200, set())[0] == []


def test_a_blank_candidate_is_incomplete_never_zero() -> None:
    values = form(candidate_2=no(), candidate_1=n(100))
    assert problems(values, 200, {"candidate_2"}) == ([], ["incomplete"])
    assert problems(form(candidate_2=no()), 200, {"candidate_2"})[0] == ["candidate_1", "candidate_2"]


def test_no_figure_to_check_against_doubts_the_candidates() -> None:
    values = form(total=no(), valid=no())
    assert problems(values, 200, {"total", "valid"})[0] == ["candidate_1", "candidate_2"]


def test_more_votes_than_the_register() -> None:
    assert problems(form(), 90, set())[0] == ["candidate_1", "candidate_2", "total", "registered", "valid"]
    assert faults(form(registered=n(90)), 90) == ["over_register"]
    assert faults(form(registered=n(103)), 103) == []
    assert faults(form(registered=n(102)), 102) == ["over_register"], "rejected ballots count towards turnout"
    assert faults(form(), None) == []


def test_faults_when_read_correctly() -> None:
    assert faults(form(total=n(70)), 200) == ["sums_differ"]
    assert faults(form(registered=n(5749)), 200) == ["differs_from_register"]
    assert faults(form(registered=no()), 200) == ["incomplete"]
    assert faults(form(total=no("dash_only")), 200) == ["total_left_blank"]


def test_a_line_through_an_empty_box_is_a_doubt_for_votes_only() -> None:
    """The ink check sees writing in a box with one line through it."""
    assert problems(form(objected=no("dash_only"), disputed=no("dash_only")), 200, set())[0] == []
    assert problems(form(objected=no()), 200, set())[0] == ["objected"], "nobody saw the line"
    for f in ("candidate_1", "registered", "rejected", "total", "valid"):
        assert f in problems(form(**{f: no("dash_only")}), 200, set())[0]


@pytest.mark.parametrize("wrong", [{"total": n(103), "valid": n(103)}, {"total": n(103)}, {"valid": n(103)}])
def test_rejected_ballots_in_a_total_are_the_only_difference_accepted(wrong: dict[str, Value]) -> None:
    slip = form(**wrong)  # 60 + 40 votes, and 3 rejected
    assert problems(slip, 200, set()) == ([], ["total_includes_rejected"])
    assert "over_register" not in faults(slip, 103), "the rejected are added once"
    assert "over_register" in faults(slip, 102)
    others = [{f: n(v + d) for f, v in ((f, x.value or 0) for f, x in wrong.items())} for d in (-1, 1)]
    for other in [*others, {"rejected": n(2)}, {"rejected": no()}, {"candidate_1": n(61)}, {"candidate_1": no()},
                  {"candidate_2": no("unreadable")}, {"total": no()}, {"valid": no("dash_only")}]:
        found, flags = problems(slip | other, 200, set())
        assert found and "total_includes_rejected" not in flags, other


def test_one_rejected_ballot_explains_nothing() -> None:
    """A 1 that nobody saw in a candidate's box makes the same difference."""
    assert problems(form(total=n(101), valid=n(101), rejected=n(1)), 200, set())[0]


def test_a_digit_that_may_be_lost() -> None:
    def written(*texts: str) -> dict[str, Value]:
        return {f"candidate_{i}": Value(t, int(t) if t else None, "written" if t else "blank") for i, t in enumerate(texts, 1)}
    assert not digit_may_be_lost(written("060", "000"), [])
    assert digit_may_be_lost(written("060", "00"), []) and digit_may_be_lost(written("060", "000"), ["candidate_2"])
    assert digit_may_be_lost(written("060", ""), ["candidate_2"])
    assert not digit_may_be_lost(written("061", "000"), ["candidate_1", "total"]), "the 1 on the border was read"
