"""Checks on one reading of a station form. Pure functions, no database.

A doubt means we may have read the paper wrongly: ask a stronger model, then people.
A flag means the paper itself is faulty: publish it as written and say so."""
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

Mark = Literal["written", "blank", "dash_only", "unreadable"]


@dataclass(frozen=True)
class Value:
    as_written: str
    value: int | None
    mark: Mark

    def __post_init__(self) -> None:
        if self.value is not None and (self.mark != "written" or self.value < 0):
            raise ValueError("only a written box has a number, and it is never negative")

    @property
    def says(self) -> tuple[int | None, str]:
        """What is compared. An empty box and one with only a dash both say that there is no number, which is never 0."""
        return self.value, "blank" if self.mark == "dash_only" else self.mark


NOT_READ = Value("", None, "unreadable")
NOT_VOTES = ("objected", "disputed")  # in no total and no check on the votes


def agree(a: Mapping[str, Value], b: Mapping[str, Value], fields: Iterable[str]) -> set[str]:
    """The fields two readings do NOT agree on. A field missing from either is a disagreement."""
    return {f for f in fields if f not in a or f not in b or a[f].says != b[f].says}


def _candidates(values: Mapping[str, Value]) -> list[str]:
    return [f for f in values if f.startswith("candidate_")]


def _number(values: Mapping[str, Value], field: str) -> int | None:
    return values[field].value if field in values else None


def votes_cast(values: Mapping[str, Value]) -> int | None:
    """The candidates' votes added up. None when one of them has no number."""
    votes = [_number(values, f) for f in _candidates(values)]
    return None if not votes or None in votes else sum(v or 0 for v in votes)


def total_includes_rejected(values: Mapping[str, Value]) -> bool:
    """The officer added the rejected ballots to one or both totals of the valid votes. IEBC then counts the candidates'
    votes, and so do we. One rejected ballot is not enough: a 1 that nobody saw makes the same difference.
    Evidence: 10 forms of one by-election, all right against its 35B, and the ink limits in border.py were set on the same
    forms. No 2017 form tests it. So these forms come first when people check what AI read."""
    votes, rejected = votes_cast(values), _number(values, "rejected")
    if votes is None or rejected is None or rejected < 2:
        return False
    totals = {_number(values, "total"), _number(values, "valid")}
    return votes + rejected in totals and totals <= {votes, votes + rejected}


def line_seen(prep: Mapping[str, Any]) -> bool:
    return {"objected", "disputed"} <= {*prep.get("crossed_out", {}).get("rejected", ())}


def all_dashes(values: Mapping[str, Value]) -> bool:
    return all(f in values and values[f].mark == "dash_only" for f in ("rejected", *NOT_VOTES))


def nothing_in(values: Mapping[str, Value], prep: Mapping[str, Any]) -> set[str]:
    """The boxes without a number, whatever the models read: no writing, or for the rejected ballots a line that runs on
    through the objected and the disputed ones too, when both totals are known and every written one is just the candidates' votes. A lone stroke
    could be a 1. The same stroke in all three boxes is not: then a dash in each is enough, without the line in the picture. The line stays a dash:
    nobody wrote a 0. Evidence: 2 of 263 forms of three by-elections had a dash in all three, and IEBC's constituency form had 000 or nothing there."""
    empty, votes = set(prep.get("empty_boxes", ())), votes_cast(values)
    if votes is None or "rejected" in prep.get("ink_at_border", ()) or not (line_seen(prep) or all_dashes(values)):
        return empty
    marks = {f: values[f].mark if f in values else "unreadable" for f in ("rejected", "objected", "disputed", "total", "valid")}
    totals = {n for f in ("total", "valid") if (n := _number(values, f)) is not None}
    if marks["rejected"] == "dash_only" and {marks["objected"], marks["disputed"]} <= {"dash_only", "blank"} and totals == {votes} and "unreadable" not in marks.values():
        empty.add("rejected")
    return empty


def digit_may_be_lost(values: Mapping[str, Value], ink_at_border: Collection[str]) -> bool:
    """Could a candidate's number have a digit that nobody saw? A box read as none has ink on its border, or the numbers
    are not all written with as many digits as the others ("00" among "000")."""
    boxes = {f: values[f] for f in _candidates(values)}
    return any(not v.value and f in ink_at_border for f, v in boxes.items()) or len(
        {sum(ch.isdigit() for ch in v.as_written) for v in boxes.values()}) > 1


def _wrong_sums(values: Mapping[str, Value]) -> list[str]:
    """The fields that could explain why the figures do not add up; empty when they do."""
    if total_includes_rejected(values):
        return []
    candidates = _candidates(values)
    votes = sum(values[f].value or 0 for f in candidates)
    one_is_unknown = any(values[f].mark == "unreadable" for f in candidates)
    total, valid = _number(values, "total"), _number(values, "valid")

    def fits(figure: int | None) -> bool:
        return figure is None or votes == figure or (one_is_unknown and votes < figure)

    if total is not None and valid is not None and total != valid:
        if fits(total) == fits(valid):
            return [*(candidates if not fits(total) else []), "total", "valid"]
        return ["total"] if fits(valid) else ["valid"]
    if fits(total) and fits(valid):
        return []
    if total is not None and valid is not None:
        return candidates  # two figures agree with each other, so a candidate's number is the likelier mistake
    return [*candidates, "valid" if total is None else "total"]


def _over_register(values: Mapping[str, Value], registered: int | None) -> list[str]:
    if registered is None:
        return []
    votes = sum(values[f].value or 0 for f in _candidates(values))
    if not total_includes_rejected(values):  # else the rejected would be added twice
        votes = max(votes, _number(values, "total") or 0, _number(values, "valid") or 0)
    if votes > registered:
        return [*_candidates(values), "total", "valid"]
    return ["rejected"] if votes + (_number(values, "rejected") or 0) > registered else []


def _differs_from_register(values: Mapping[str, Value], registered: int | None) -> bool:
    return None not in (registered, _number(values, "registered")) and _number(values, "registered") != registered


def _incomplete(values: Mapping[str, Value]) -> list[str]:
    needed = [*_candidates(values), "registered", "rejected", "valid"]
    fields = [f for f in needed if f in values and values[f].mark != "written"]
    return fields + (["total"] if "total" in values and values["total"].mark == "unreadable" else [])


def faults(values: Mapping[str, Value], registered_in_register: int | None) -> list[str]:
    """What is wrong with the paper, if every value was read correctly."""
    found = {
        "total_left_blank": "total" in values and values["total"].mark in ("blank", "dash_only"),
        "sums_differ": bool(_wrong_sums(values)),
        "total_includes_rejected": total_includes_rejected(values),
        "over_register": bool(_over_register(values, registered_in_register)),
        "differs_from_register": _differs_from_register(values, registered_in_register),
        "incomplete": bool(_incomplete(values)),
    }
    return [name for name, yes in found.items() if yes]


def problems(
    values: Mapping[str, Value], registered_in_register: int | None, empty_boxes: Collection[str], wrong_sum_accepted: bool = False
) -> tuple[list[str], list[str]]:
    """(fields we doubt, flags on the paper). `empty_boxes` are the fields the ink check found no writing in.
    A field left out of `values` is not judged. `wrong_sum_accepted`: the officer is known to have added wrongly."""
    doubts: set[str] = set()
    for field, v in values.items():
        ink_disagrees = (v.mark == "written") == (field in empty_boxes)  # a number in an empty box, or a blank with ink
        if field in NOT_VOTES and v.mark == "dash_only":
            ink_disagrees = False  # one pen line through several boxes, common on real forms. A vote needs a clearer sign
        if ink_disagrees or v.mark == "unreadable" or (v.mark == "written" and v.value is None):
            doubts.add(field)
    if _differs_from_register(values, registered_in_register):
        doubts.add("registered")
    doubts.update([] if wrong_sum_accepted else _wrong_sums(values), _over_register(values, registered_in_register))
    if all(f in values and values[f].value is None for f in ("total", "valid")):
        doubts.update(_candidates(values))  # no figure to check the votes against
    unconfirmed = ("sums_differ", "over_register", "differs_from_register")  # doubts until people confirm them
    flags = [f for f in faults(values, registered_in_register) if f not in unconfirmed]
    if "total" in doubts and "total_left_blank" in flags:
        flags.remove("total_left_blank")
    if doubts.intersection(_incomplete(values)):
        flags.remove("incomplete")
    return [f for f in values if f in doubts], flags
