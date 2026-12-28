"""Votes that our copy of a station form does not show, taken from IEBC's constituency (or ward) form. The owner's rule: only
these numbers, only from a table in which everything adds up, and never against a digit that we can see. The form says so in
public, and it never counts as a match with IEBC's form."""
from collections import defaultdict
from collections.abc import Iterable

from app.checks import NOT_VOTES, Value
from app.db import Conn, Row, audit, tx
from app.derived import BAD_SUMS
from app.settling.accepting import accept
from app.settling.asking import is_report
from app.settling.base import FILLED, REGISTERED, live_tasks, lock_version, public, saved_rows, vote_fields
from app.settling.readings import settle_ai


def fill_all(b_version_id: str) -> None:
    """After a B form is read: every station form on it that still waits."""
    with tx() as c:
        waiting = c.execute(
            """SELECT f.current_version_id AS id FROM derived_rows d JOIN form_versions b ON b.id = d.version_id JOIN forms bf ON bf.current_version_id = b.id
                 JOIN forms f ON f.station_id = d.station_id AND f.seat_id = bf.seat_id JOIN form_versions v ON v.id = f.current_version_id
               WHERE d.version_id = %s AND v.votes_status = 'needs_people' ORDER BY f.id""", (b_version_id,)).fetchall()
    for v in waiting:
        fill(v["id"])


def fill(version_id: str) -> bool:
    """False: nothing changed, and people decide."""
    with tx() as c:
        try:
            with c.transaction():
                _fill(c, version_id)
            return True
        except _LeaveIt:
            return False


class _LeaveIt(Exception):
    """This form is for people."""


def _need(fine: object) -> None:
    if not fine:
        raise _LeaveIt


def _fill(c: Conn, version_id: str) -> None:
    v = lock_version(c, version_id)
    _need(v and v["station_id"] and v["votes_status"] == "needs_people" and not v["prep"].get("other_station"))
    assert v
    live, settled = live_tasks(c, version_id), saved_rows(c, "field_results", version_id)
    _need(not any(t["reason"] != "doubt" or t["disputed"] or t["kind"] in ("station", "detail") or is_report(c, t) for t in live.values()))
    (b, printed), seen, cut = _printed(c, v), _seen(c, v), v["prep"].get("cut_off") or ()
    fields = [f for f in vote_fields(c, version_id) if f != REGISTERED]
    # The valid votes stand on the form a second time, away from the edge. This says that both papers are about the same count.
    _need(printed and printed["valid"].says in {x.says for x in seen["valid"]})
    new: dict[str, Value] = {}
    for f in fields:
        if f in NOT_VOTES or (f in settled and settled[f]["read"].says == printed[f].says):
            continue
        ours = [*seen[f], *([settled[f]["read"]] if f in settled else [])]
        if f in cut and not (f in settled and settled[f]["settled_by"] == "reviewer"):
            _need(not ours or any(_fits(x, printed[f]) for x in ours))
        else:  # the whole number is in our picture: one of the readings must have seen it, and nothing else may be settled
            _need(f not in settled and printed[f].says in {x.says for x in ours})
        if f in cut or f in live:
            new[f] = printed[f]
    _need(new)
    answered = [live.pop(f)["id"] for f in ("whole_form", *new) if f in live]
    c.execute("UPDATE tasks SET state = 'cancelled', closed_at = now() WHERE id = ANY(%s)", (answered,))
    c.execute("UPDATE claims SET state = 'not_needed' WHERE task_id = ANY(%s) AND state = 'active'", (answered,))
    for f, x in new.items():
        accept(c, {"version_id": version_id, "field": f, **public(x), "settled_by": "iebc", "task_id": None, "answers_needed": None, "from_version": b,
                   "reason": "Our copy of this form does not show it. It is on IEBC's constituency form."}, settled.get(f), is_vote=True)
    audit(c, "system", FILLED, {"version_id": version_id, "fields": sorted(new), "from_version_id": b})
    rest = {f: seen[f][0] for f in fields if f not in new and f not in settled and f not in live and seen[f]}
    try:
        _need(settle_ai(c, version_id, v["generation"], rest))
    except ValueError as e:  # the rest is in doubt too
        raise _LeaveIt from e


def _fits(ours: Value, printed: Value) -> bool:
    """The digits we see are the first ones of the printed number: "00" of 001. The last one may be cut through: 201 of 206."""
    digits, full = "".join(ch for ch in ours.as_written if ch in "0123456789"), f"{printed.value:03}"
    return bool(digits) and (full.startswith(digits) or (len(digits) == len(full) and digits[:-1] == full[:-1]))


def _printed(c: Conn, v: Row) -> tuple[str, dict[str, Value]]:
    """The B form, and this station's row on it, if a current B form has it and all of that form adds up."""
    row = c.execute(
        """SELECT b.id, d.cells FROM derived_rows d JOIN form_versions b ON b.id = d.version_id JOIN forms f ON f.current_version_id = b.id
           WHERE d.station_id = %s AND f.seat_id = %s AND NOT b.flags && %s ORDER BY b.fetched_at DESC, b.id LIMIT 1""",
        (v["station_id"], v["seat_id"], list(BAD_SUMS))).fetchone()
    cells = {f: Value(x["as_written"], 0 if x["mark"] == "dash_only" else x["value"], "written") for f, x in row["cells"].items()
             if x["value"] is not None or x["mark"] == "dash_only"} if row else {}
    if row is None or not {f for f in vote_fields(c, v["id"]) if f not in ("total", REGISTERED, *NOT_VOTES)} <= cells.keys():
        return "", {}
    return row["id"], cells | {"total": cells["valid"]}


def _seen(c: Conn, v: Row) -> dict[str, list[Value]]:
    """What AI could read in each box of our own copy."""
    out: dict[str, list[Value]] = defaultdict(list)
    rows: Iterable[Row] = c.execute(
        """SELECT x.* FROM readings r JOIN reading_values x ON x.reading_id = r.id WHERE r.version_id = %s AND r.generation = %s
           AND r.pass IN ('first_pass', 'second_pass') AND r.raw->>'picture' <> 'marked' AND NOT r.raw ? 'unusable'
           AND x.mark <> 'unreadable' ORDER BY r.id""", (v["id"], v["generation"]))
    for x in rows:
        out[x["field"]].append(Value(x["as_written"], x["value"], x["mark"]))
    return out

