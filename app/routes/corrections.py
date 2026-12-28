"""A reviewer corrects a decision of their own, and an admin that of any reviewer. The earlier decision stays as it is: the
correction is a new one beside it, on a new question about the same number, and both are in the public log."""
from typing import Annotated

from fastapi import APIRouter
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, StringConstraints

from app import settle, tasks
from app.db import Conn, Row, audit, tx
from app.own_work import OWN_WORK
from app.routes.reviews import conclude
from app.settling.base import READING
from app.staff_sessions import Staff
from app.tasks import fail, same

router = APIRouter()

# Decisions on votes that took effect. `mine`: this person was one of those who decided it.
DECIDED = f"""SELECT t.*, v.votes_status, f.id AS form_id, st.centre_name AS name, st.stream, v.votes_status = ANY(%(counted)s) AS in_tally,
    EXISTS (SELECT 1 FROM review_cases r WHERE r.task_id = t.id AND r.staff_id = %(staff)s AND r.decision IS NOT NULL
      AND {same('r.decision')} = {same('t.result')}) AS mine,
    ARRAY(SELECT field FROM proposed_results WHERE version_id = t.version_id AND task_id = t.id
      UNION SELECT r.field FROM field_results r WHERE r.version_id = t.version_id AND r.task_id = t.id AND NOT EXISTS (
        SELECT 1 FROM proposed_results p WHERE p.version_id = r.version_id AND p.field = r.field)) AS resting
  FROM tasks t JOIN form_versions v ON v.id = t.version_id JOIN forms f ON f.current_version_id = v.id
  JOIN stations st ON st.id = f.station_id
  WHERE t.state = 'resolved' AND t.kind IN ('number', 'whole_form') AND t.result IS NOT NULL"""


def about(staff: Row) -> Row:
    return {"staff": staff["id"], "admin": staff["role"] == "admin", "counted": list(settle.COUNTED)}


@router.get("/staff/decisions")
def decisions(staff: Staff, form: str | None = None) -> Row:
    """The last 100 decisions this person may correct: their own, and for an admin everybody's. Only numbers that still rest
    on the decision are listed. Nothing says who else decided."""
    with tx() as c:
        rows = c.execute(
            f"""SELECT * FROM ({DECIDED}) d WHERE (mine OR %(admin)s) AND resting <> '{{}}'
                AND (%(form)s::text IS NULL OR form_id = %(form)s) ORDER BY closed_at DESC, id LIMIT 100""",
            about(staff) | {"form": form}).fetchall()
    return {"items": [{
        "id": r["id"], "form_id": r["form_id"], "station": {"name": r["name"], "stream": r["stream"]}, "decided_at": r["closed_at"],
        "mine": r["mine"], "in_tally": r["in_tally"],
        "numbers": [{"field": f, "label": tasks.label(f, {}), **x} for f, x in r["result"].items() if f in r["resting"]],
    } for r in rows]}


class Correction(BaseModel):
    field: str = Field(max_length=100, description="Which number of that decision was wrong")
    mark: tasks.Mark
    as_written: str = Field(default="", max_length=100)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500)] = Field(
        description="Made public with the result")


@router.post("/reviews/{review_id}/correction")
def correct(review_id: str, body: Correction, staff: Staff) -> Row:
    """Correct one number. On a form that is not in the tally it takes effect as any decision does. In the tally the old
    number stays counted, marked under review, until as many reviewers as for a marked number have given the same."""
    with tx() as c:  # first the person, then the form, as when somebody is suspended
        person = c.execute("SELECT role FROM staff WHERE id = %s AND NOT suspended FOR SHARE", (staff["id"],)).fetchone()
        staff = staff | (person or fail(401, "sign_in_needed", "Please sign in."))
        if not c.execute("SELECT 1 FROM tasks WHERE id = %s", (review_id,)).fetchone():
            fail(404, "not_found", "This is not a decision you can correct.")
        _, current = tasks.lock_task(c, review_id)
        old = c.execute(f"SELECT * FROM ({DECIDED}) d WHERE id = %(id)s AND (mine OR %(admin)s)",
                        about(staff) | {"id": review_id}).fetchone()
        if not old or not current:
            fail(404, "not_found", "This is not a decision you can correct.")
        if body.field not in old["resting"]:
            fail(409, "decided_again", "This number was decided again since. Look at the newer decision.")
        if old["votes_status"] in READING:
            fail(409, "still_reading", "AI is reading this form now. Try again in a few minutes.")
        answer = {body.field: tasks.typed_value("number", tasks.Typed(mark=body.mark, as_written=body.as_written))}
        unchanged = c.execute(f"SELECT {same('%s::jsonb')} = {same('%s::jsonb')} AS yes",
                              (Jsonb(answer), Jsonb({body.field: old["result"][body.field]}))).fetchone()
        if unchanged and unchanged["yes"]:
            fail(409, "same_number", "That is what was decided before.")
        task = new_question(c, old, body.field)
        if c.execute(f"SELECT 1 FROM tasks t WHERE id = %(task)s AND {OWN_WORK}",
                     {"task": task["id"], "mine": staff["seen_as"]}).fetchone():
            fail(409, "your_own_report", "You marked this form or answered this task yourself, so someone else must decide.")
        saved = c.execute(
            """INSERT INTO review_cases AS r (task_id, staff_id, decision, reason, decided_at) VALUES (%s, %s, %s, %s, clock_timestamp())
               ON CONFLICT (task_id, staff_id) DO UPDATE SET decision = excluded.decision, reason = excluded.reason,
                 decided_at = excluded.decided_at WHERE r.decision IS NULL""",
            (task["id"], staff["id"], Jsonb(answer), body.reason)).rowcount
        if not saved:
            fail(409, "already_decided", "You have already corrected this number. Another reviewer must confirm it.")
        audit(c, "reviewer", "decision_corrected", {"version_id": task["version_id"], "field": body.field})
        return conclude(c, task, answer)


def new_question(c: Conn, old: Row, field: str) -> Row:
    """Never easier than the old one. In the tally, or when a correction is corrected, it takes as many reviewers as a marked
    number: else one person could try numbers until the sums fit."""
    task_id = settle.open_task(c, old["version_id"], "number", field, "doubt")
    if not task_id:
        fail(409, "case_closed", "This case is closed, or the form was replaced.")
    task = c.execute(
        """UPDATE tasks SET answers_needed = greatest(answers_needed, %(x)s), max_answers = greatest(max_answers, %(most)s, %(x)s),
             disputed = disputed OR %(harder)s OR (SELECT count(*) > 1 FROM tasks o WHERE o.version_id = %(v)s
               AND o.state = 'resolved' AND o.result ? %(field)s)
           WHERE id = %(id)s RETURNING *""",
        {"id": task_id, "x": old["answers_needed"], "most": old["max_answers"], "harder": old["disputed"] or old["in_tally"],
         "v": old["version_id"], "field": field}).fetchone()
    assert task
    return task
