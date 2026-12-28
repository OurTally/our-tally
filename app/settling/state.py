"""The state of a form after any change: its status, its flags, and what people must still be asked."""
from collections.abc import Mapping

from psycopg.types.json import Jsonb

from app import checks, derived
from app.checks import Value
from app.db import Conn, Row, audit
from app.settling.accepting import accept_proposals
from app.settling.asking import add_task, is_report
from app.settling.base import (
    COUNTED,
    OWN_FLAGS,
    READING,
    REGISTERED,
    doubtful,
    live_tasks,
    lock_version,
    saved_rows,
    set_status,
    setting,
    vote_fields,
    wrong_sum_accepted,
)


def update_form(c: Conn, v: Row, fields: list[str], approved: bool = False) -> None:
    """After any decision: accept proposals that are ready, work out flags and status, ask people about what became
    doubtful, and compare with the derived forms. `approved`: a reviewer has just typed every number."""
    version_id, counted = v["id"], v["votes_status"] in COUNTED
    _forget_unlisted(c, v)
    results, proposed, live = saved_rows(c, "field_results", version_id), saved_rows(c, "proposed_results", version_id), _asked(c, version_id)
    rows = {f: r for f, r in (results | proposed).items() if f in fields}
    missing = [f for f in fields if f not in rows and f != REGISTERED]
    if missing and v["votes_status"] in READING:
        return  # AI has not finished; this answer is kept for when it has
    read = {f: r["read"] for f, r in rows.items()}
    checking = set(fields) if "whole_form" in live else live.keys() & set(fields)
    crossed = v["prep"].get("crossed_out", {})  # what AI took for empty because of a line is judged again with the new numbers
    doubts = doubtful(v, fields, read, [f for f, x in read.items() if x.mark != "written" and not (f in crossed and rows[f]["settled_by"] == "ai")])
    ask = [f for f in doubts if f in rows and rows[f]["settled_by"] == "ai"]
    faults = checks.faults(read, v["register"])
    if not missing and "sums_differ" in faults and not ask and any(f.startswith("candidate_") for f in doubts):
        # People confirmed every candidate and it still does not add up: now ask about the figures AI read.
        ask = [f for f in ("total", "valid") if f in rows and rows[f]["settled_by"] == "ai"]
    second_look = _fits_another_way(c, v, rows, read) if not missing and "sums_differ" in faults and not any(
        f.startswith("candidate_") for f in live) else []  # another vote that is still asked about may explain the sum
    if second_look:
        ask = []  # one clear suspect: no need to ask about the others
    unsure = {*ask, *second_look, *(checking & set(doubts))}

    if approved and "over_register" in faults:
        v = v | {"over_approved": _figures(v, read)}
        c.execute("UPDATE form_versions SET over_approved = %s WHERE id = %s", (Jsonb(v["over_approved"]), version_id))
    held = _over_unapproved(v, read)
    if counted and not missing and _over_unapproved(v, {f: results[f]["read"] for f in fields if f in results}):
        counted = False  # the register changed under the numbers that are counted now
        if held:  # the proposed ones do not fit it either: they wait for a reviewer, not for helpers
            ask, unsure = [], set()
    if proposed and not unsure and not held:
        accept_proposals(c, version_id)
        proposed = {}

    station = results.get("station")
    # Whatever a task about the station was opened for: with another station's code on it, only a reviewer lets the form count.
    other_station = station["as_written"] != v["station_code"] if station else bool(v["prep"].get("other_station"))
    challenges = [t for t in live.values() if t["kind"] != "detail" and _is_challenge(t)]
    if counted:
        settled = not (challenges or unsure or proposed or held or other_station)
        status = _settled_status(rows) if settled else "under_review"
    elif missing or unsure or held or other_station or any(t["reason"] == "doubt" for t in challenges):
        status = "needs_people"
    else:
        status = "under_review" if challenges else _settled_status(rows)
    set_status(c, version_id, status)
    if not (counted and (proposed or unsure)):  # else the flags still describe the numbers that are counted
        if missing or unsure:
            faults = [f for f in faults if f != "sums_differ"]  # not the paper's fault until people have confirmed it
        if "registered" in rows and rows["registered"]["settled_by"] == "ai":
            faults = [f for f in faults if f != "differs_from_register"]  # nor this
        if any(r["settled_by"] == "ai" and r["task_id"] for r in rows.values()):  # see splitting.py
            faults = [*faults, "iebc_number_used"]
        if wrong_sum_accepted(v, read) and v["prep"].get("iebc_votes_used", True):
            faults = [*faults, "iebc_votes_used"]
        flags = [*faults, *(f for f in v["flags"] if f not in OWN_FLAGS)]
        c.execute("UPDATE form_versions SET flags = %s WHERE id = %s", (flags, version_id))

    for f in ask:
        if f not in checking:
            add_task(c, version_id, "number", f, "doubt")
    for f in second_look:
        add_task(c, version_id, "number", f, "doubt", for_reviewer=True)
    if held and not unsure and not missing:
        add_task(c, version_id, "whole_form", "whole_form", "doubt", for_reviewer=True)
    if other_station and "station" not in live:
        add_task(c, version_id, "station", "station", "doubt", for_reviewer=True)
    live = live_tasks(c, version_id)
    c.execute(
        "UPDATE field_results SET under_review = (%s OR field = ANY(%s)) WHERE version_id = %s AND field = ANY(%s)",
        ("whole_form" in live and _is_challenge(live["whole_form"]), [*(f for f, t in live.items() if _is_challenge(t)), *proposed],
         version_id, fields),
    )
    if v["votes_status"] in COUNTED or status in (*COUNTED, "needs_people"):  # a B form may settle the last doubt
        derived.refresh_for_station(c, v["station_id"], v["seat_id"])


def _forget_unlisted(c: Conn, v: Row) -> None:
    """A few volunteers typed another number of registered voters than the register has. That is no proof against the officer,
    who may have corrected it beside the box: we go by the register. After a report, enough people decide, and that stays."""
    gone = c.execute("""DELETE FROM field_results WHERE version_id = %s AND field = %s AND settled_by = 'people' AND answers_needed < %s
                        AND value IS DISTINCT FROM %s RETURNING as_written, value, mark""",
                     (v["id"], REGISTERED, setting(c, "answers_needed")["close_or_disputed"], v["register"])).fetchone()  # fmt: skip
    if gone:
        audit(c, "system", "number_withdrawn", {"version_id": v["id"], "field": REGISTERED, "old": gone})


def _asked(c: Conn, version_id: str) -> dict[str, Row]:
    """The open tasks, without a doubt about the paper's registered voters: that needs no person, and holds no votes back.
    A number AI settled before the register changed, a check and a report stay."""
    live = live_tasks(c, version_id)
    task = live.get(REGISTERED)
    if task is None or task["reason"] not in ("doubt", "derived_mismatch") or is_report(c, task) or c.execute(
            "SELECT 1 FROM field_results WHERE version_id = %s AND field = %s AND settled_by = 'ai'", (version_id, REGISTERED)).fetchone():
        return live
    c.execute("UPDATE tasks SET state = 'cancelled', closed_at = now() WHERE id = %s", (task["id"],))
    c.execute("UPDATE claims SET state = 'not_needed' WHERE task_id = %s AND state = 'active'", (task["id"],))
    audit(c, "system", "check_withdrawn", {"version_id": version_id, "field": REGISTERED})
    del live[REGISTERED]
    return live


def _fits_another_way(c: Conn, v: Row, rows: Mapping[str, Row], read: Mapping[str, Value]) -> list[str]:
    """Votes that a few volunteers typed, where an AI reading saw another number that makes the officer's total right. Digits
    written over each other look like either. The sum may point at it but never decides: a reviewer looks."""
    votes, figures = checks.votes_cast(read), {read[f].value for f in ("total", "valid")}
    if votes is None or len(figures) != 1 or None in figures:
        return []
    few = [f for f, r in rows.items() if f.startswith("candidate_") and r["settled_by"] == "people"
           and r["answers_needed"] < setting(c, "answers_needed")["close_or_disputed"]]
    seen = c.execute("""SELECT DISTINCT x.field, x.value FROM readings r JOIN reading_values x ON x.reading_id = r.id
                        WHERE r.version_id = %s AND r.generation = %s AND x.field = ANY(%s) AND x.value IS NOT NULL""",
                     (v["id"], v["generation"], few)).fetchall()  # fmt: skip
    return sorted({x["field"] for x in seen if {votes - (read[x["field"]].value or 0) + x["value"]} == figures})


def _is_challenge(task: Row) -> bool:
    """A check of a number nobody doubts is not one, until someone marks that number as wrong."""
    return bool(task["reason"] != "audit" or task["disputed"])


def _figures(v: Row, read: Mapping[str, Value]) -> Row:
    return {f: x.value for f, x in read.items() if f not in ("registered", "objected", "disputed")} | {"register": v["register"]}


def _over_unapproved(v: Row, read: Mapping[str, Value]) -> bool:
    """More votes than the register has voters, and no reviewer approved exactly these figures."""
    return "over_register" in checks.faults(read, v["register"]) and _figures(v, read) != v["over_approved"]


def register_changed(c: Conn, *station_ids: int) -> None:
    """Check these stations' forms again. Call this once, after changing their registered voters, in the same
    transaction: all their forms are locked here first, in the usual order.
    A counted form that now has more votes than voters is no longer counted until a reviewer approves its numbers."""
    forms = c.execute("SELECT current_version_id AS id FROM forms WHERE station_id = ANY(%s) ORDER BY forms.id FOR NO KEY UPDATE",
                      (list(station_ids),)).fetchall()
    for f in forms:
        v = lock_version(c, f["id"]) if f["id"] else None
        if v and v["votes_status"] not in READING:
            update_form(c, v, vote_fields(c, v["id"]))
            audit(c, "system", "register_changed", {"version_id": v["id"], "registered_voters": v["register"]})


def _settled_status(rows: Mapping[str, Row]) -> str:
    return "ai_agreed" if all(r["settled_by"] == "ai" for r in rows.values()) else "people_confirmed"
