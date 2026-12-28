"""Derived forms (B): compare every printed row with our own settled station (A) forms.
A difference makes people look at our A reading again. It never changes an A number, except one that AI read two ways:
see app/settling/splitting.py."""
from collections import Counter
from collections.abc import Iterable, Mapping

from psycopg.types.json import Jsonb

from app import checks, settle
from app.checks import Value
from app.db import Conn, Row, audit
from app.settling.base import REGISTERED, wrong_sum_accepted

TOTAL_ROW = "total"  # row_code of the printed column totals
BAD_SUMS = ("row_sums_differ", "column_totals_differ", "column_totals_missing", "row_repeated")
Cells = Mapping[str, Value]


def _fields(c: Conn, version_id: str) -> list[str]:
    return [f for f in settle.vote_fields(c, version_id) if f not in ("total", "objected", "disputed")]


def _printed_number(v: Value | None) -> int | None:
    """The number a printed cell stands for: "-" means none. A blank or unreadable cell stands for nothing."""
    if v is None:
        return None
    return 0 if v.mark == "dash_only" else v.value


def _same(b: Value, a: Value) -> bool:
    """An empty box and a dash both say that there is no number, so they do not differ."""
    return b.says == a.says or (b.mark == "dash_only" and a.mark == "written" and a.value == 0)


def _lock_b(c: Conn, version_id: str) -> Row | None:
    """Lock a B form and its version. None if it was replaced."""
    v = settle.lock_version(c, version_id)
    if v is None:
        return None
    form = c.execute("SELECT * FROM forms WHERE current_version_id = %s", (version_id,)).fetchone()
    if form is None or not form["form_type"].endswith("B"):
        raise ValueError("not a B form")
    return form


def lock_stations(c: Conn, form: Row) -> None:
    """Lock our forms of the stations a B form covers. Do this before touching its comparisons: a station that settles
    holds its own form and then writes one. Do everything else first, because meanwhile none of them can settle."""
    _lock_a_forms(c, form["seat_id"], [s["id"] for s in _stations(c, form["area_id"])])


def _stations(c: Conn, area_id: int) -> list[Row]:
    return c.execute(
        """WITH RECURSIVE down AS (SELECT id FROM areas WHERE id = %s
             UNION ALL SELECT a.id FROM areas a JOIN down ON a.parent_id = down.id)
           SELECT s.id, s.code FROM stations s JOIN down ON down.id = s.ward_id ORDER BY s.code""",
        (area_id,),
    ).fetchall()


# Reading a B form --------------------------------------------------------------------------------------------


def _check_sums(rows: list[tuple[str, Cells]], fields: list[str]) -> list[tuple[str, str]]:
    """(where, flag) for everything that does not add up. A cell we could not read never adds up."""
    found = [(code, "row_repeated") for code, n in Counter(code for code, _ in rows).items() if n > 1]
    for code, cells in rows:
        votes = [_printed_number(cells.get(f)) for f in fields if f.startswith("candidate_")]
        if None in votes or sum(n or 0 for n in votes) != _printed_number(cells.get("valid")):
            found.append((code, "row_sums_differ"))
    totals = next((cells for code, cells in rows if code == TOTAL_ROW), None)
    if totals is None:
        return [*found, (TOTAL_ROW, "column_totals_missing")]
    for f in fields:
        column = [_printed_number(cells.get(f)) for code, cells in rows if code != TOTAL_ROW]
        if None in column or sum(n or 0 for n in column) != _printed_number(totals.get(f)):
            found.append((f, "column_totals_differ"))
    return found


def store_rows(c: Conn, version_id: str, rows: Iterable[tuple[str, Cells]]) -> list[str]:
    """Save a B reading: (15-digit station code, cells) for each row, and ("total", cells) for the column totals.
    Returns what does not add up, as "where: flag"; the flags are also saved on the version. Then call compare_form."""
    form = _lock_b(c, version_id)
    if form is None:
        return ["form: replaced"]
    rows = list(rows)
    found = _check_sums(rows, _fields(c, version_id))
    c.execute("DELETE FROM derived_rows WHERE version_id = %s", (version_id,))
    seen: Counter[str] = Counter()
    new: list[Row] = []
    for code, cells in rows:
        seen[code] += 1
        row_code = code if seen[code] == 1 else f"{code}#{seen[code]}"  # keep a repeated row, never drop it
        stored = {f: {"as_written": v.as_written, "value": v.value, "mark": v.mark} for f, v in cells.items()}
        new.append({"row_code": row_code, "code": code, "cells": stored})
    c.execute(
        """INSERT INTO derived_rows (version_id, row_code, station_id, cells)
           SELECT %s, x.row_code, s.id, x.cells FROM jsonb_to_recordset(%s) AS x (row_code text, code text, cells jsonb)
           LEFT JOIN stations s ON s.election_id = %s AND s.code = x.code""",
        (version_id, Jsonb(new), form["election_id"]),
    )
    flags = [f for f in BAD_SUMS if any(f == flag for _, flag in found)]
    c.execute("UPDATE form_versions SET flags = %s WHERE id = %s", (flags, version_id))
    lock_stations(c, form)
    c.execute("DELETE FROM comparisons WHERE version_id = %s", (version_id,))
    return [f"{where}: {flag}" for where, flag in found]


# Comparing ---------------------------------------------------------------------------------------------------


def compare_form(c: Conn, version_id: str) -> None:
    """Compare every row of a B form, and every station of its area, with our A forms."""
    form = _lock_b(c, version_id)
    if form is None:
        return
    stations = _stations(c, form["area_id"])
    results = _compare(c, version_id, form["seat_id"], stations, every_row=True)
    if results:
        audit(c, "system", "derived_form_compared", {"version_id": version_id, "rows": dict(results)})


def refresh_for_station(c: Conn, station_id: int, seat_id: int) -> None:
    """Compare one station again on every current B form that covers it, after its A form changed."""
    station = c.execute("SELECT id, code FROM stations WHERE id = %s", (station_id,)).fetchall()
    forms = c.execute(
        """WITH RECURSIVE up AS (SELECT a.id, a.parent_id FROM areas a JOIN stations s ON s.ward_id = a.id WHERE s.id = %s
             UNION ALL SELECT a.id, a.parent_id FROM areas a JOIN up ON a.id = up.parent_id)
           SELECT f.current_version_id AS id FROM forms f JOIN up ON up.id = f.area_id
           WHERE f.seat_id = %s AND right(f.form_type, 1) = 'B' AND f.current_version_id IS NOT NULL ORDER BY 1""",
        (station_id, seat_id),
    ).fetchall()
    for b in forms:
        _compare(c, b["id"], seat_id, station, every_row=False)


def _compare(c: Conn, version_id: str, seat_id: int, stations: list[Row], every_row: bool) -> Counter[str]:
    new: list[Row] = []
    a_forms = _a_forms(c, seat_id, [s["id"] for s in stations])  # locks them, so read our rows only after this
    if every_row:
        c.execute("DELETE FROM comparisons WHERE version_id = %s", (version_id,))
    rows = c.execute("SELECT * FROM derived_rows WHERE version_id = %s ORDER BY row_code", (version_id,)).fetchall()
    if not rows:
        return Counter()  # not read yet
    fields = _fields(c, version_id)
    known = {s["id"] for s in stations}
    recheck: list[tuple[str, str, Value]] = []
    splits: list[tuple[str, str, Value]] = []
    unsettled: list[tuple[str, Cells]] = []

    def save(row_code: str, a: Row | None, result: str, differing: list[str]) -> None:
        new.append({"row_code": row_code, "a_version_id": a["id"] if a else None, "result": result, "differing": differing})

    for row in rows:
        if row["station_id"] in known:
            a = a_forms.get(row["station_id"])
            result, differing = _compare_row(row["cells"], a, fields)
            save(row["row_code"], a, result, differing)
            if a and result == "differs":
                recheck += [(a["id"], f, _value(row["cells"][f])) for f in differing if f != REGISTERED]
            if a and a["votes_status"] == "needs_people":
                unsettled.append((a["id"], {f: _value(x) for f, x in row["cells"].items()}))
            if a and a["votes_status"] in (*settle.COUNTED, "needs_people") and "valid" in a["values"]:
                apart = _compare_row(row["cells"], a | {"votes_status": "under_review"}, fields)[1]
                if len(apart) == 1 and apart[0].startswith("candidate_"):
                    splits.append((a["id"], apart[0], _value(row["cells"][apart[0]])))
        elif every_row and row["row_code"] != TOTAL_ROW:
            save(row["row_code"], None, "station_not_listed", [])
    printed = {r["station_id"] for r in rows}
    for s in stations:
        if s["id"] not in printed:
            save(s["code"], a_forms.get(s["id"]), "differs", ["row_missing"])
    c.execute(  # all at once: every station form of the area is locked now
        """INSERT INTO comparisons (version_id, row_code, a_version_id, result, differing)
           SELECT %s, x.* FROM jsonb_to_recordset(%s) AS x (row_code text, a_version_id text, result row_result, differing text[])
           ON CONFLICT (version_id, row_code) DO UPDATE SET a_version_id = excluded.a_version_id,
             result = excluded.result, differing = excluded.differing, at = now()""",
        (version_id, Jsonb(new)),
    )
    for a_version_id, field, printed_value in recheck:
        settle.open_task(c, a_version_id, "number", field, "derived_mismatch", printed_value)
    for a_version_id, field, printed_value in splits:
        settle.settle_split(c, a_version_id, field, printed_value)
    for a_version_id, cells in unsettled:
        settle.settle_wrong_sum(c, a_version_id, cells)
    return Counter(x["result"] for x in new)


def _lock_a_forms(c: Conn, seat_id: int, station_ids: list[int]) -> tuple[dict[int, str], list[Row]]:
    """Lock our current A form of each station, in a fixed order. Returns the version of each station, and the versions."""
    forms = c.execute(
        """SELECT station_id, current_version_id FROM forms WHERE seat_id = %s AND station_id = ANY(%s)
           ORDER BY id FOR NO KEY UPDATE""",
        (seat_id, station_ids),
    ).fetchall()
    current = {f["station_id"]: f["current_version_id"] for f in forms if f["current_version_id"]}
    versions = c.execute(
        "SELECT id, votes_status, prep FROM form_versions WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (list(current.values()),)
    ).fetchall()
    return current, versions


def _a_forms(c: Conn, seat_id: int, station_ids: list[int]) -> dict[int, Row]:
    """Our current A form of each station, locked, with its settled values."""
    current, versions = _lock_a_forms(c, seat_id, station_ids)
    by_id: dict[str, Row] = {v["id"]: {**v, "values": {}} for v in versions}
    for r in c.execute("SELECT * FROM field_results WHERE version_id = ANY(%s)", (list(by_id),)):
        by_id[r["version_id"]]["values"][r["field"]] = Value(r["as_written"], r["value"], r["mark"])
    return {station: by_id[version] for station, version in current.items()}


def _value(cell: Row) -> Value:
    return Value(cell.get("as_written") or "", cell.get("value"), cell["mark"])


def _compare_row(cells: Row, a: Row | None, fields: list[str]) -> tuple[str, list[str]]:
    if a is None:
        return "station_form_missing", []
    if a["votes_status"] not in settle.COUNTED:
        return "not_settled_yet", []
    printed = {f: _value(x) for f, x in cells.items()}
    fields = [f for f in fields if f != REGISTERED or f in a["values"]]
    readable = [f for f in fields if f in printed and printed[f].mark != "unreadable"]
    differing = [f for f in readable if f not in a["values"] or not _same(printed[f], a["values"][f])]
    if "valid" in differing and (checks.total_includes_rejected(a["values"]) or wrong_sum_accepted(a, a["values"])) and printed["valid"].value == checks.votes_cast(a["values"]):
        differing.remove("valid")  # IEBC corrected the officer's sum, and we count it as they do
    ours = a["values"]
    if "valid" in differing and ours["valid"].value is None and "total" in ours and ours["total"].value == printed["valid"].value is not None:
        differing.remove("valid")  # a station form has the valid votes twice, and the officer filled in one of the two
    if differing:
        return "differs", differing
    # A cell we could not read on the B form says nothing against the A form, but it is not a match either.
    return ("matches" if len(readable) == len(fields) else "not_settled_yet"), []


def form_confirmed(c: Conn, version_id: str) -> bool:
    """True only when every station matches, none is missing, extra or repeated, and all the sums are right."""
    row = c.execute(
        """SELECT f.area_id, ARRAY(SELECT row_code FROM derived_rows WHERE version_id = v.id AND row_code <> %s) AS printed,
             ARRAY(SELECT row_code FROM comparisons WHERE version_id = v.id AND result = 'matches') AS matching
           FROM form_versions v JOIN forms f ON f.id = v.form_id AND f.current_version_id = v.id
           WHERE v.id = %s AND f.area_id IS NOT NULL AND NOT v.flags && %s""",
        (TOTAL_ROW, version_id, list(BAD_SUMS)),
    ).fetchone()
    if row is None or not row["printed"]:
        return False
    return set(row["matching"]) == set(row["printed"]) == {s["code"] for s in _stations(c, row["area_id"])}
