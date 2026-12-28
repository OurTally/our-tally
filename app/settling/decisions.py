"""Accepting what enough people or reviewers answered."""
from collections.abc import Mapping
from typing import Literal

from psycopg.types.json import Jsonb

from app import tasks
from app.checks import Value
from app.db import Conn, Row
from app.settling.accepting import decide
from app.settling.base import live_tasks, lock_version, setting, vote_fields
from app.settling.correcting import withdraw_questions
from app.settling.readings import ai_saw
from app.settling.state import update_form
from app.settling.versions import reject_version


def settle_task(c: Conn, task_id: str, answer: Mapping[str, Row], by: Literal["people", "reviewer"], reason: str) -> bool:
    """Accept the answer to a task and close the task. `answer` is {field: {as_written, value, mark}}, with every vote
    field for a whole form. `reason` is published. The saved answers are counted here again.
    False: nothing changed. The task is closed or cancelled, the form was replaced, too few people or reviewers gave
    this answer for the X stored on the task, or people agree on something no AI reading saw: that is for a reviewer.
    A reviewer naming another station rejects the version; make_current can then give it to the right form."""
    seen = c.execute("SELECT version_id FROM tasks WHERE id = %s", (task_id,)).fetchone()
    v = lock_version(c, seen["version_id"]) if seen else None
    if v:
        live_tasks(c, v["id"])  # locks them all, in a fixed order
    task = c.execute("SELECT * FROM tasks WHERE id = %s FOR UPDATE", (task_id,)).fetchone()
    if v is None or task is None or task["state"] != {"people": "open", "reviewer": "reviewer"}[by]:
        return False
    if v["area_id"] is not None:
        return False  # a ward or constituency form has no votes of its own to settle: a reviewer can only reject the file
    fields = vote_fields(c, v["id"])
    if task["reason"] == "known" or not answer or set(answer) != set(fields if task["kind"] == "whole_form" else [task["field"]]):
        raise ValueError(f"not an answer to this task: {sorted(answer)}")
    read = {f: Value(x["as_written"], x["value"], x["mark"]) for f, x in answer.items()}
    if any(f in fields and x.mark == "written" and x.value is None for f, x in read.items()):
        raise ValueError("a written vote needs its number")
    if not _enough_agree(c, task, answer, by) or (by == "people" and ai_saw(c, task_id, answer) is False):
        return False
    c.execute(
        "UPDATE tasks SET state = %s::task_state, result = %s, closed_at = now() WHERE id = %s",
        ("agreed" if by == "people" else "resolved", Jsonb(dict(answer)), task_id),
    )
    c.execute("UPDATE claims SET state = 'not_needed' WHERE task_id = %s AND state = 'active'", (task_id,))
    decide(c, v, task, fields, read, by, reason)
    if task["kind"] == "detail":
        if not any(t["kind"] == "detail" for t in live_tasks(c, v["id"]).values()):
            c.execute("UPDATE form_versions SET details_status = 'done' WHERE id = %s", (v["id"],))
    elif v["station_id"] is not None:
        if task["kind"] == "station" and by == "reviewer" and read["station"].as_written != v["station_code"]:
            reject_version(c, v["id"], reason, by)
        else:
            if by == "reviewer" and task["kind"] == "number":
                withdraw_questions(c, v, task, fields)
            update_form(c, v, fields, approved=by == "reviewer" and task["kind"] == "whole_form")
    return True


def _enough_agree(c: Conn, task: Row, answer: Mapping[str, Row], by: str) -> bool:
    if by == "reviewer":
        row = c.execute(
            f"""SELECT count(DISTINCT r.staff_id) AS n FROM review_cases r JOIN staff s ON s.id = r.staff_id AND NOT s.suspended
                WHERE r.task_id = %s AND r.decision IS NOT NULL
                AND {tasks.same('r.decision')} = {tasks.same('%s::jsonb')}""",
            (task["id"], Jsonb(dict(answer))),
        ).fetchone()
        assert row
        return bool(row["n"] >= setting(c, "reviewers_needed")["close_or_disputed" if task["disputed"] else "normal"])
    row = c.execute(
        f"""SELECT count(*) AS networks FROM counted_answers k
            WHERE k.task_id = %s AND {tasks.same('k.answer')} = {tasks.same('%s::jsonb')}""",
        (task["id"], Jsonb(dict(answer))),
    ).fetchone()
    assert row
    return bool(row["networks"] >= task["answers_needed"])
