"""What every part of settling needs: locking a form, its fields, results and tasks."""
from collections.abc import Collection, Mapping
from typing import Any, Literal

from app import checks
from app.checks import Value
from app.db import Conn, Row, audit
from app.jobs import LAST, enqueue

OTHER_VOTE_FIELDS = ("total", "registered", "rejected", "objected", "disputed", "valid")
COUNTED = ("ai_agreed", "people_confirmed", "under_review")
READING = ("received", "preprocessed", "escalated")  # the AI is still working on it
FILLED = "filled_from_b"  # some votes come from IEBC's B form, see filling.py
OWN_FLAGS = ("total_left_blank", "sums_differ", "total_includes_rejected", "over_register", "differs_from_register", "incomplete", FILLED)
# Turnout and the limit on votes use the register, so the figure on the paper is shown but never waited for.
REGISTERED = "registered"
LIVE = "state IN ('open', 'reviewer') AND reason <> 'known'"
NOT_USABLE = "not usable: "  # start of failed_reason on a version a reviewer rejected


def lock_version(c: Conn, version_id: str) -> Row | None:
    """Lock the form, then the version, until commit. None if this is not the form's current version.
    A version not yet matched to a form has form_id None. NO KEY UPDATE excludes every other writer, like
    FOR UPDATE, but lets other transactions insert rows that only point at this form or version."""
    seen = c.execute("SELECT form_id FROM form_versions WHERE id = %s", (version_id,)).fetchone()
    if seen is None:
        return None
    form = c.execute("SELECT * FROM forms WHERE id = %s FOR NO KEY UPDATE", (seen["form_id"],)).fetchone()
    v = c.execute("SELECT * FROM form_versions WHERE id = %s FOR NO KEY UPDATE", (version_id,)).fetchone()
    assert v
    if v["form_id"] != seen["form_id"]:  # it was matched to a form while we waited
        return lock_version(c, version_id)
    place: Row = {"seat_id": None, "station_id": None, "area_id": None, "station_code": None, "register": None}
    if form is None:
        return v | place
    if form["current_version_id"] != version_id:
        return None
    place |= {k: form[k] for k in ("seat_id", "station_id", "area_id")}
    station = c.execute("SELECT code, registered_voters FROM stations WHERE id = %s", (form["station_id"],)).fetchone()
    if station:
        place |= {"station_code": station["code"], "register": station["registered_voters"]}
    return v | place


def is_current(c: Conn, version_id: str) -> bool:
    sql = "SELECT 1 FROM form_versions v JOIN forms f ON f.id = v.form_id WHERE v.id = %s AND f.current_version_id = v.id"
    return c.execute(sql, (version_id,)).fetchone() is not None


def vote_fields(c: Conn, version_id: str) -> list[str]:
    rows = c.execute(
        """SELECT ballot_order FROM form_versions v JOIN forms f ON f.id = v.form_id
           JOIN candidates USING (seat_id) WHERE v.id = %s ORDER BY ballot_order""",
        (version_id,),
    ).fetchall()
    return [*(f"candidate_{r['ballot_order']}" for r in rows), *OTHER_VOTE_FIELDS] if rows else []


def is_rejected(v: Row) -> bool:
    return (v["failed_reason"] or "").startswith(NOT_USABLE)


def is_detail(field: str) -> bool:
    return field == "serial_number" or field.startswith("detail_")


def public(v: Value) -> Row:
    return {"as_written": v.as_written, "value": v.value, "mark": v.mark}


def saved_rows(c: Conn, table: Literal["field_results", "proposed_results"], version_id: str) -> dict[str, Row]:
    rows = c.execute(f"SELECT * FROM {table} WHERE version_id = %s", (version_id,)).fetchall()
    return {r["field"]: {**r, "read": Value(r["as_written"], r["value"], r["mark"])} for r in rows}


def live_tasks(c: Conn, version_id: str) -> dict[str, Row]:
    rows = c.execute(f"SELECT * FROM tasks WHERE version_id = %s AND {LIVE} ORDER BY id FOR UPDATE", (version_id,)).fetchall()
    return {r["field"]: r for r in rows}


def set_status(c: Conn, version_id: str, status: str) -> None:
    v = c.execute("""UPDATE form_versions v SET votes_status = %s::votes_status WHERE id = %s RETURNING generation,
                     details_status = 'waiting' AND prep ? 'original' AND EXISTS (SELECT 1 FROM forms WHERE id = v.form_id AND station_id IS NOT NULL) AS unread""",
                  (status, version_id)).fetchone()
    if v and v["unread"] and status not in READING:  # the votes are done, or with people: now the officer's remarks
        enqueue(c, "officer_remarks", version_id, v["generation"], priority=LAST)


def setting(c: Conn, key: str) -> Any:
    row = c.execute("SELECT value FROM settings WHERE key = %s", (key,)).fetchone()
    if row is None:
        raise LookupError(key)
    return row["value"]


def advance(c: Conn, version_id: str, generation: int, to: Literal["preprocessed", "escalated"]) -> bool:
    """Move a form on to its next reading step. False: nothing changed, because the form was replaced, restarted,
    already that far, or already with people or settled. Just stop."""
    before = {"preprocessed": ("received",), "escalated": ("received", "preprocessed")}[to]
    v = lock_version(c, version_id)
    if v is None or v["generation"] != generation or v["votes_status"] not in before or is_rejected(v):
        return False
    set_status(c, version_id, to)
    audit(c, "system", to, {"version_id": version_id, "generation": generation})
    return True


def doubtful(v: Row, fields: list[str], read: dict[str, Value], accepted_blank: Collection[str]) -> list[str]:
    unread = {f: checks.NOT_READ for f in fields if f.startswith("candidate_") and f not in read}
    empty = {*checks.nothing_in(read | unread, v["prep"]), *accepted_blank}
    return checks.problems(read | unread, v["register"], empty, wrong_sum_accepted(v, read))[0]


def sum_figures(read: Mapping[str, Value]) -> Row:
    return {f: x.value for f, x in read.items() if f.startswith("candidate_") or f in ("total", "valid")}


def wrong_sum_accepted(v: Row, read: Mapping[str, Value]) -> bool:
    """Is it known that the officer added exactly these figures wrongly? See wrong_sum.py. With any other figure it is not."""
    return "wrong_sum" in v["prep"] and v["prep"]["wrong_sum"] == sum_figures(read)
