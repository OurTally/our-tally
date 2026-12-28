"""Opening tasks for people and reviewers."""
from psycopg.types.json import Jsonb

from app.checks import NOT_VOTES, Value
from app.db import Conn, Row, audit
from app.settling.base import (
    COUNTED,
    is_rejected,
    live_tasks,
    lock_version,
    saved_rows,
    set_status,
    setting,
    vote_fields,
)

PRIORITY = {"doubt": 1, "report": 2, "derived_mismatch": 2, "audit": 5}  # app/sampling.py gives checks 3, 4 or 5; details have 6


def _report_again(c: Conn, version_id: str, field: str) -> tuple[bool, bool]:
    """(may this field be checked for a report, only by a reviewer). A report that was decided reopens once, for a
    reviewer, after reports from X different networks. A report may have joined a task opened for another
    reason, so the tasks that reports point to are what counts."""
    decided = c.execute(
        """SELECT count(*) AS n, max(closed_at) AS last FROM tasks t WHERE version_id = %s AND field = %s
           AND state IN ('agreed', 'resolved')
           AND (reason = 'report' OR EXISTS (SELECT 1 FROM reports r WHERE r.task_id = t.id))""",
        (version_id, field),
    ).fetchone()
    assert decided
    if decided["n"] != 1:
        return decided["n"] == 0, False
    again = c.execute(
        "SELECT count(DISTINCT network_sha) AS n FROM reports WHERE version_id = %s AND field = %s AND at > %s",
        (version_id, field, decided["last"]),
    ).fetchone()
    assert again
    return again["n"] >= setting(c, "answers_needed")["close_or_disputed"], True


def _mismatch_decided(c: Conn, version_id: str, field: str, printed: Row, ours: Value) -> bool:
    """Did people already decide our number while looking at exactly this difference?"""
    return c.execute(
        """SELECT 1 FROM tasks WHERE version_id = %(v)s AND field = %(f)s AND state IN ('agreed', 'resolved')
             AND printed @> %(printed)s AND result->%(f)s->'value' = %(value)s AND result->%(f)s->>'mark' = %(mark)s
           UNION ALL SELECT 1 FROM proposed_results WHERE version_id = %(v)s AND field = %(f)s""",
        {"v": version_id, "f": field, "printed": Jsonb([printed]), "value": Jsonb(ours.value), "mark": ours.mark},
    ).fetchone() is not None


def open_task(
    c: Conn, version_id: str, kind: str, field: str, reason: str, printed: Value | None = None, generation: int | None = None,
    priority: int = 9,
) -> str | None:
    """Ask people about a field, `station` or `whole_form`, or reuse the task already asking. Counted numbers stay
    counted, marked under review. None: the form was replaced, or this was already decided and does not reopen.
    For a report, save the `reports` row first and then its `task_id`: repeated reports are counted here.
    `printed` is the different number on a B form, for a derived_mismatch. Workers pass their `generation`: None comes
    back if the form was restarted since."""
    v = lock_version(c, version_id)
    if v is None or is_rejected(v) or generation not in (None, v["generation"]):
        return None
    fields = vote_fields(c, version_id)
    if (kind == "number" and field not in fields) or (kind in ("station", "whole_form") and field != kind):
        raise ValueError(f"unknown field for {kind}: {field}")
    live, results = live_tasks(c, version_id).get(field), saved_rows(c, "field_results", version_id)
    may, for_reviewer = True, v["area_id"] is not None  # a ward or constituency form is no question for volunteers
    if reason == "report" and not (live and is_report(c, live)):
        may, for_reviewer = _report_again(c, version_id, field)
    elif reason == "audit" and not live:
        may = c.execute("""SELECT 1 FROM tasks WHERE version_id = %s AND field = %s AND reason = 'audit'
                           AND state IN ('agreed', 'resolved')""", (version_id, field)).fetchone() is None  # fmt: skip
    figure = {"value": printed.value, "mark": printed.mark} if printed else None
    if figure and field in results:
        may = not _mismatch_decided(c, version_id, field, figure, results[field]["read"])
    if not may:
        return None
    asked = fields if kind == "whole_form" else [field]
    decided = results | saved_rows(c, "proposed_results", version_id)
    if any(f in decided and decided[f]["settled_by"] == "reviewer" for f in asked):
        for_reviewer = True  # people cannot overrule a reviewer
    task_id = add_task(c, version_id, kind, field, reason, for_reviewer, priority=priority)
    if figure:
        c.execute("UPDATE tasks SET printed = printed || %s WHERE id = %s AND NOT printed @> %s",
                  (Jsonb([figure]), task_id, Jsonb([figure])))  # fmt: skip
    if reason == "audit" and v["votes_status"] in COUNTED:
        return task_id  # nobody doubts these numbers, so nothing changes in public
    c.execute("UPDATE field_results SET under_review = true WHERE version_id = %s AND field = ANY(%s)", (version_id, asked))
    if kind == "detail":
        c.execute("UPDATE form_versions SET details_status = 'needs_people' WHERE id = %s", (version_id,))
    elif v["votes_status"] in COUNTED:
        set_status(c, version_id, "under_review")
    elif reason == "doubt":  # a mark or an audit does not stop AI from finishing its reading
        set_status(c, version_id, "needs_people")
    return task_id


def send_to_people(c: Conn, election_id: str, reason: str, limit: int = 500) -> int:
    """While AI is down: ask people for every number on station forms that wait for an AI reading. Their AI jobs then find
    nothing to do. `reason` is published. Returns how many forms were sent; call it again until that is 0."""
    waiting = c.execute(
        """SELECT v.id, v.generation FROM forms f JOIN form_versions v ON v.id = f.current_version_id
           WHERE f.election_id = %s AND f.station_id IS NOT NULL AND v.votes_status IN ('preprocessed', 'escalated')  -- so its seat is open
           ORDER BY f.id LIMIT %s FOR NO KEY UPDATE OF f""", (election_id, limit)).fetchall()
    sent = [w["id"] for w in waiting if open_task(c, w["id"], "whole_form", "whole_form", "doubt", generation=w["generation"])]
    if sent:
        audit(c, "admin", "sent_to_people", {"election_id": election_id, "version_ids": sent, "reason": reason})
    return len(sent)


def is_report(c: Conn, task: Row) -> bool:
    return task["reason"] == "report" or c.execute(
        "SELECT 1 FROM reports WHERE task_id = %s LIMIT 1", (task["id"],)).fetchone() is not None  # fmt: skip


def _cut_off(c: Conn, version_id: str, kind: str, field: str) -> bool:
    """The scan ends in the middle of this number. Volunteers would type the digits that are left, so a reviewer looks."""
    row = c.execute("SELECT prep->'cut_off' AS cut FROM form_versions WHERE id = %s", (version_id,)).fetchone()
    cut = (row and row["cut"]) or []
    return bool(cut) and (kind == "whole_form" or field in cut)


def add_task(
    c: Conn, version_id: str, kind: str, field: str, reason: str, for_reviewer: bool = False, x: int = 0, priority: int = 9
) -> str:
    """The version must be locked. An existing task keeps the highest X and the most urgent priority it reached;
    `x` and `priority` carry over what an earlier task had reached."""
    usual = 6 if kind == "detail" else PRIORITY[reason]
    if reason == "doubt" and field in NOT_VOTES:
        usual = 2  # after votes and totals, but before any check: the form is not counted until this is answered
    priority = min(priority, usual)
    disputed = reason in ("report", "derived_mismatch")
    ai_look = "waiting" if reason == "report" and kind != "detail" else None
    x = max(x, setting(c, "answers_needed")["close_or_disputed" if disputed else "normal"])
    for_reviewer = for_reviewer or _cut_off(c, version_id, kind, field)
    live = live_tasks(c, version_id).get(field)
    if live:
        x, priority = max(x, live["answers_needed"]), min(priority, live["priority"])
        c.execute("UPDATE tasks SET disputed = disputed OR %s, ai_look = coalesce(ai_look, %s) WHERE id = %s",
                  (disputed, ai_look, live["id"]))  # fmt: skip
        state = "reviewer" if for_reviewer else live["state"]
        if (x, priority, state) == (live["answers_needed"], live["priority"], live["state"]):
            return str(live["id"])
        c.execute(
            """UPDATE tasks SET priority = %s, answers_needed = %s, max_answers = greatest(max_answers, %s),
                 state = %s::task_state WHERE id = %s""",
            (priority, x, x, state, live["id"]),
        )
        task_id, action = str(live["id"]), "check_raised"
    else:
        state = "reviewer" if for_reviewer or kind == "station" else "open"  # volunteers do not know the codes
        row = c.execute(
            """INSERT INTO tasks (version_id, kind, field, reason, priority, answers_needed, max_answers, state, disputed, ai_look)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s::task_state, %s, %s) RETURNING id""",
            (version_id, kind, field, reason, priority, x, max(x, setting(c, "max_answers")), state, disputed, ai_look),
        ).fetchone()
        assert row
        task_id, action = str(row["id"]), "check_opened"
    audit(c, "system", action,  # never says why: helpers could read it
          {"version_id": version_id, "field": field, "answers_needed": x,
           "with_reviewer": state == "reviewer"})  # fmt: skip
    return task_id
