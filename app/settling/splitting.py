"""One number that AI read in two ways, settled by the officer's total and IEBC's own form."""
from itertools import combinations

from app import checks
from app.checks import Value
from app.db import Conn, Row
from app.settling.accepting import accept
from app.settling.asking import is_report
from app.settling.base import (
    REGISTERED,
    doubtful,
    is_rejected,
    live_tasks,
    lock_version,
    saved_rows,
    setting,
    vote_fields,
)
from app.settling.state import update_form


def settle_split(c: Conn, version_id: str, field: str, printed: Value) -> bool:
    """AI's readings of a candidate's votes split between two numbers. Take the one a B form prints, `printed`, when the
    officer's total fits it too. The form gets the flag `iebc_number_used`: this number is no check on IEBC any more.
    Call it with the question already open: that question is closed. False: nothing changed, people decide.
    Never against a reviewer, as many people as a disputed number needs, or while someone's report is open."""
    v = lock_version(c, version_id)
    if v is None or is_rejected(v):
        return False
    live, settled = live_tasks(c, version_id), saved_rows(c, "field_results", version_id)
    task, ours, fields = live.get(field), settled.get(field), vote_fields(c, version_id)
    # A number that volunteers settled waits with a reviewer only because the total does not fit it: see state.py.
    asked = task is not None and (task["state"] == "open" or (task["reason"] == "doubt" and ours is not None and ours["settled_by"] == "people"))
    if task is None or not asked or is_report(c, task) or {"whole_form", "station"} & live.keys():
        return False
    if ours and (ours["settled_by"] == "reviewer" or (ours["answers_needed"] or 0) >= setting(c, "answers_needed")["close_or_disputed"]):
        return False
    read = {f: r["read"] for f, r in settled.items() if f in fields} | {field: printed}
    if {*fields} - {*read} - {REGISTERED} or saved_rows(c, "proposed_results", version_id):
        return False
    figures = {read[f].value for f in ("total", "valid")} - {None}
    if read["total"].value is None or figures != {checks.votes_cast(read)}:
        return False
    if field in doubtful(v, fields, read, [f for f, x in read.items() if x.mark != "written"]):
        return False
    evidence = _split(c, v, field, printed, ours["read"] if ours else None)
    if evidence is None:
        return False
    c.execute("UPDATE tasks SET state = 'cancelled', closed_at = now() WHERE id = %s", (task["id"],))
    c.execute("UPDATE claims SET state = 'not_needed' WHERE task_id = %s AND state = 'active'", (task["id"],))
    accept(c, {"version_id": version_id, "field": field, "as_written": evidence[0]["as_written"], "value": printed.value,
               "mark": "written", "settled_by": "ai", "task_id": task["id"], "answers_needed": None,
               "reading_ids": [r["id"] for r in evidence],
               "reason": "AI read this number two ways. This one fits the officer's total and IEBC's form."}, ours, is_vote=True)  # fmt: skip
    update_form(c, v, fields)
    return True


def _split(c: Conn, v: Row, field: str, printed: Value, ours: Value | None) -> tuple[Row, Row] | None:
    """Two readings by different models that say `printed`, if every reading says either that or one other number, ours."""
    rows = c.execute(
        """SELECT r.id, r.model, r.pass, x.as_written, x.value, x.mark FROM readings r JOIN reading_values x ON x.reading_id = r.id
           WHERE r.version_id = %s AND r.generation = %s AND x.field = %s AND r.pass IN ('first_pass', 'second_pass')
             AND r.raw->>'picture' IN ('prepared', 'original', 'normalized', 'both') AND NOT r.raw ? 'unusable' ORDER BY r.id""",
        (v["id"], v["generation"], field)).fetchall()
    said = {r["value"] for r in rows}
    if None in said or len(said) != 2 or printed.value not in said or (ours and ours.value not in said):
        return None
    for a, b in combinations([r for r in rows if r["value"] == printed.value], 2):
        strong = [a["pass"], b["pass"]].count("second_pass")
        if a["model"] != b["model"] and strong < 2 and (v["prep"].get("gate") or strong):
            return a, b
    return None
