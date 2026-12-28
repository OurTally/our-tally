"""From the saved readings of a station form to results and tasks for people."""
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from app import checks, settle
from app.checks import NOT_READ, Value
from app.db import tx
from app.settling.base import REGISTERED
from app.swapped import put_right
from app.workers import prompts
from app.workers.form import Form, note, still
from app.workers.reading import Values

UNSUMMED = ("rejected", "objected", "disputed")  # no sum and no register would show a mistake in these


@dataclass(frozen=True)
class Reading[T]:
    model: str
    picture: str
    seen: T
    part: int = 0  # of a long station table


def saved_readings[T](form: Form, parse: Callable[[dict[str, Any]], T]) -> list[Reading[T]]:
    """Every usable reading of this generation, oldest first."""
    with tx() as c:
        rows = c.execute(
            """SELECT model, raw FROM readings WHERE version_id = %s AND generation = %s AND pass IN ('first_pass', 'second_pass')
               AND raw->>'picture' <> 'marked' AND NOT raw ? 'unusable' ORDER BY id""", (form.version_id, form.generation)).fetchall()
    return [Reading(r["model"], r["raw"]["picture"], parse(r["raw"]["answer"]), r["raw"].get("part", 0)) for r in rows]


def read_form(form: Form) -> Callable[[dict[str, Any]], Values]:
    return lambda answer: prompts.read_boxes(answer, form.fields)


def pairs[T](form: Form, readings: Sequence[Reading[T]]) -> list[tuple[Reading[T], Reading[T]]]:
    """Readings that may confirm each other: two different models that saw the same picture. The second pass sees both
    pictures, and its models never confirm each other: one of the first two must have read the same. When pre-process
    failed its checks, the first two are not enough by themselves."""
    return [(a, b) for a, b in combinations(readings, 2) if a.model != b.model and a.picture != "both"
            and (b.picture == "both" or (a.picture == b.picture and form.prep["gate"]))]


def weigh(form: Form, readings: Sequence[Reading[Values]]) -> tuple[Values, set[str]]:
    """The two readings with the fewest doubts between them, and those doubts."""
    def others(f: str, some: Iterable[Reading[Values]]) -> set[tuple[int | None, str]]:
        return {r.seen[f].says for r in some} - {NOT_READ.says}

    allowed = pairs(form, readings)
    best: tuple[Values, set[str]] = {}, set(form.fields)
    for a, b in allowed:
        found, seen = checks.agree(a.seen, b.seen, form.fields), a.seen
        if "rejected" in form.prep.get("crossed_out", ()) and b.seen["rejected"].mark == "dash_only" and seen["rejected"].mark == "blank":
            seen = seen | {"rejected": b.seen["rejected"]}  # a line that one of them saw, whichever answered first
        empty = checks.nothing_in(seen, form.prep)
        # The votes they read differently are left out of the sum: else one of them would put every other vote in doubt.
        unclear = {f: NOT_READ for f in found if f in form.names}
        found |= set(checks.problems(seen | unclear, form.register, empty - unclear.keys())[0])
        found |= {f for f in checks.problems(b.seen, form.register, form.prep["empty_boxes"])[0] if f in checks.NOT_VOTES}
        newest = [r for r in readings if r.picture == readings[-1].picture and readings[-1].picture not in (a.picture, b.picture)]
        agreed = {f: [(x, y) for x, y in allowed if others(f, [x]) == others(f, [y])] for f in form.fields}
        for f in set(form.fields) - found:
            ours = {a.seen[f].says}
            elsewhere = others(f, newest) | others(f, (x for pair in agreed[f] for x in pair))  # contradicted by a later step,
            if f in UNSUMMED:  # or by two other models, or, where no sum would show a mistake, by anyone
                elsewhere |= others(f, readings)
            if elsewhere - ours:
                found.add(f)
        if checks.total_includes_rejected(a.seen):
            in_sum = {*form.names, "total", "valid", "rejected"}
            # Accepted only when both models agree on every number of the sum, and no digit can be missing from it.
            if found & in_sum or any(checks.digit_may_be_lost(r.seen, form.prep.get("ink_at_border", form.names)) for r in (a, b)):
                found |= in_sum
        if not form.prep["gate"]:
            found.add("total")  # no ink check was possible, and models fill in blank totals with the right sum
        # A line through "rejected" says nothing by itself: all that speaks for it must be sure, in every reading.
        if "rejected" in empty - {*form.prep["empty_boxes"]} and (found & {*form.names, "total", "valid", "objected", "disputed"} or any(
                r.seen["rejected"].mark not in ("blank", "dash_only") or {r.seen["total"].value, r.seen["valid"].value} - {
                    None, checks.votes_cast(seen)} or not (checks.line_seen(form.prep) or checks.all_dashes(r.seen)) for r in readings)):
            found.add("rejected")
        if len(found) < len(best[1]):
            best = seen, found
    return best


def paper_is_wrong(form: Form, readings: Sequence[Reading[Values]]) -> bool:
    """Both first models read the same in every box of both pictures, and no ink check doubts a digit. What does not add up
    is then on the paper, and a third model would only read the same again."""
    seen = readings[0].seen if readings else {}
    if not form.prep["gate"] or len({(r.model, r.picture) for r in readings if r.picture != "both"}) < 4 or any(
            r.seen[f].says != seen[f].says or seen[f].mark == "unreadable" for r in readings for f in form.fields):
        return False
    ink = any((v.mark == "written") == (f in form.prep["empty_boxes"]) for f, v in seen.items() if f not in checks.NOT_VOTES)
    return not ink and not checks.digit_may_be_lost(seen, form.prep.get("ink_at_border", form.names))


def accept(form: Form, values: Values, doubtful: Iterable[str]) -> None:
    """Settle `values`, except the doubtful fields, which people are asked about."""
    with tx() as c:
        if still(c, form) is None:
            return
        rows = [r for r in c.execute("SELECT * FROM field_results WHERE version_id = %s", (form.version_id,)) if r["field"] in form.fields]
        decided = {r["field"]: Value(r["as_written"], r["value"], r["mark"]) for r in rows}
        typed = {r["field"]: NOT_READ for r in rows if r["settled_by"] == "people" and r["field"] in form.names}  # see settle_ai
        asking = set(doubtful) - set(decided)
        while True:  # leaving a field out can make others impossible to check
            known = {f: x for f, x in (values | decided | typed).items() if f not in asking}
            unread = {f: NOT_READ for f in form.names if f not in known}
            empty = {*checks.nothing_in(known | unread, form.prep), *(f for f, v in decided.items() if v.mark != "written")}
            more = {f for f in checks.problems(known | unread, form.register, empty)[0] if f in known and f not in decided}
            if not more:
                break
            asking |= more
        if form.prep.get("other_station"):
            settle.open_task(c, form.version_id, "station", "station", "doubt", generation=form.generation)
        if asking >= set(form.fields):
            settle.open_task(c, form.version_id, "whole_form", "whole_form", "doubt", generation=form.generation)
            return
        for f in form.fields:
            if f in asking - {REGISTERED}:
                settle.open_task(c, form.version_id, "number", f, "doubt", generation=form.generation)
        # The ink check saw writing where both models saw only a line: kept, so that these can be found and checked again.
        note(c, form, dash_on_ink=[f for f in checks.NOT_VOTES if f in values and f not in asking and f not in empty
                                   and values[f].mark == "dash_only"])
        settle.settle_ai(c, form.version_id, form.generation, {f: x for f, x in values.items() if f not in asking})
        if not settle.settle_wrong_sum(c, form.version_id):
            settle.leave_to_reviewer(c, form.version_id)
    if form.prep.get("other_station"):
        with tx() as c:
            put_right(c, form.version_id)
