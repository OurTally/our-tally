"""Cases where people could not agree. A review's id is its task's id."""
from typing import Annotated, Any

from fastapi import APIRouter, Response
from psycopg.types.json import Jsonb
from pydantic import Field, StringConstraints

from app import settle, stations, tasks
from app.db import Conn, Row, audit, tx
from app.own_work import OWN_WORK
from app.routes.helpers import picture
from app.settling.correcting import corrected_before
from app.staff_sessions import Staff
from app.tasks import fail, same

router = APIRouter()
CASE_MINUTES = 60  # a case nobody decided in this time is also offered to someone else


def reviewers_needed(c: Conn, disputed: bool) -> int:
    return int(tasks.setting(c, "reviewers_needed")["close_or_disputed" if disputed else "normal"])


@router.post("/reviews/next", responses={204: {"description": "No case is waiting"}})
def next_review(staff: Staff) -> Any:
    """The reviewer's open case, or another: doubts first, on the form with the fewest left. They cannot choose, and never get
    one they reported, or worked on as a volunteer, or have already decided."""
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(7006)")  # one at a time, so no case goes to too many reviewers
        who = {"staff": staff["id"], "mine": staff["seen_as"], "minutes": CASE_MINUTES,
               "normal": reviewers_needed(c, False), "disputed": reviewers_needed(c, True)}
        c.execute(f"""DELETE FROM review_cases r USING tasks t WHERE t.id = r.task_id AND r.staff_id = %(staff)s
                      AND r.decision IS NULL AND {OWN_WORK}""", who)  # they marked it after getting it
        row = c.execute(
            """SELECT r.task_id AS id FROM review_cases r JOIN tasks t ON t.id = r.task_id
               WHERE r.staff_id = %(staff)s AND r.decision IS NULL AND t.state = 'reviewer' LIMIT 1""",
            who,
        ).fetchone() or c.execute(
            f"""INSERT INTO review_cases (task_id, staff_id) SELECT t.id, %(staff)s FROM tasks t WHERE t.state = 'reviewer'
                AND NOT EXISTS (SELECT 1 FROM review_cases r WHERE r.task_id = t.id AND r.staff_id = %(staff)s)
                AND NOT {OWN_WORK}
                AND (SELECT count(*) FROM review_cases r JOIN staff p ON p.id = r.staff_id
                     WHERE NOT p.suspended AND r.task_id = t.id AND r.decision IS NULL
                     AND r.claimed_at > now() - make_interval(mins => %(minutes)s))
                  < greatest(1, CASE WHEN t.disputed THEN %(disputed)s ELSE %(normal)s END
                    - coalesce((SELECT count(*) FROM review_cases r JOIN staff p ON p.id = r.staff_id
                                WHERE NOT p.suspended AND r.task_id = t.id AND r.decision IS NOT NULL
                                GROUP BY {same('r.decision')} ORDER BY 1 DESC LIMIT 1), 0))
                ORDER BY t.reason <> 'doubt', (SELECT count(*) FROM tasks o WHERE o.version_id = t.version_id   -- forms nearly done first
                  AND o.state = 'reviewer' AND o.reason = 'doubt'), random() LIMIT 1 RETURNING task_id AS id""",
            who,
        ).fetchone()
    return {"id": row["id"]} if row else Response(status_code=204)


def my_case(c: Conn, review_id: str, staff: Row) -> Row:
    """An admin may also look at what others decided, to correct it: app/routes/corrections.py."""
    row = c.execute(
        """SELECT t.*, r.decision, v.storage_key, v.media_type, v.prep
           FROM tasks t JOIN form_versions v ON v.id = t.version_id LEFT JOIN review_cases r ON r.task_id = t.id AND r.staff_id = %s
           WHERE t.id = %s AND (r.task_id IS NOT NULL OR (%s AND t.state = 'resolved'))""",
        (staff["id"], review_id, staff["role"] == "admin"),
    ).fetchone()
    return row or fail(404, "not_found", "This is not one of your cases.")


@router.get("/reviews/{review_id}")
def review(review_id: str, staff: Staff) -> Row:
    """The form, every counted answer in no order, and what people marked. Nothing points to a person. `notes` is text
    typed by strangers: show it as plain text only."""
    with tx() as c:
        case = my_case(c, review_id, staff)
        answers = c.execute(
            "SELECT answer FROM counted_answers WHERE task_id = %s ORDER BY random()", (review_id,)
        ).fetchall()
        agreed = c.execute(
            f"""SELECT (array_agg(answer))[1] AS answer FROM counted_answers WHERE task_id = %s GROUP BY {same('answer')}
                HAVING count(*) >= %s""", (review_id, case["answers_needed"])).fetchone()
        no_ai_saw_it = agreed is not None and settle.ai_saw(c, review_id, agreed["answer"]) is False
        flags = c.execute(
            """SELECT problem, count(*) AS count FROM claims WHERE task_id = %s AND counts AND state = 'flagged'
               GROUP BY problem ORDER BY problem""",
            (review_id,),
        ).fetchall()
        notes = c.execute(
            """SELECT problem, field, note FROM reports WHERE version_id = %s AND (task_id = %s OR field = %s)
               ORDER BY at DESC LIMIT 50""",
            (case["version_id"], review_id, case["field"]),
        ).fetchall()
        other = stations.waiting_for(c, case["version_id"]) if case["kind"] == "station" else None
        names = tasks.candidate_names(c, case["version_id"])
        whole = case["kind"] == "whole_form"
        fields = settle.vote_fields(c, case["version_id"]) if whole else [case["field"]]
    return {
        "id": review_id, "version_id": case["version_id"], "kind": case["kind"], "reason": case["reason"],
        "fields": [{"field": f, "label": "Number" if case["kind"] == "number" else tasks.label(f, names)}  # a name could sway
                   for f in fields], "answers": [a["answer"] for a in answers],
        # Which line to read on the whole form, without the candidate's name
        "row": tasks.label(case["field"], {}).replace("Candidate", "Row") if case["kind"] == "number" else None,
        "no_ai_saw_it": no_ai_saw_it,  # enough people agree, but on something that no AI reading of this form contained
        "ai_recheck": case["ai_recheck"], "flags": flags, "notes": notes,
        "close_up_url": None if whole else f"/reviews/{review_id}/image",
        "whole_form_url": f"/reviews/{review_id}/form", "decided": case["decision"] is not None,
        "other_form_url": f"/reviews/{review_id}/other" if other else None,
    }


@router.get("/reviews/{review_id}/image", response_class=Response)
def review_close_up(review_id: str, staff: Staff) -> Response:
    with tx() as c:
        case = my_case(c, review_id, staff)
    return picture(case, case["field"])


@router.get("/reviews/{review_id}/form", response_class=Response)
def review_form(review_id: str, staff: Staff) -> Response:
    with tx() as c:
        case = my_case(c, review_id, staff)
    return picture(case, None)


@router.get("/reviews/{review_id}/other", response_class=Response)
def review_other(review_id: str, staff: Staff) -> Response:
    """Another file that names the same station. It takes this form's place if the reviewer sends this one away."""
    with tx() as c:
        other = stations.waiting_for(c, my_case(c, review_id, staff)["version_id"])
    return picture(other or fail(404, "not_found", "No other form names this station."), None)


class Decision(tasks.Answer):
    form_type: str | None = Field(default=None, pattern="^3[4-9]A$", description="Only for a file never matched to a form")
    not_usable: bool = Field(default=False, description="Wrong form, or a photo nobody can read")
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = Field(
        default="", description="Made public with the result. Needed only to move a form or to leave it out")


@router.post("/reviews/{review_id}/decision")
def decision(review_id: str, body: Decision, staff: Staff) -> Row:
    """Save one reviewer's decision. It takes effect when enough reviewers have decided the same."""
    with tx() as c:
        case = my_case(c, review_id, staff)
        if body.not_usable and (body.mark or body.fields):
            fail(422, "two_decisions", "Give the numbers, or say the form is not usable, but not both.")
        if (body.not_usable or case["kind"] == "station") and len(body.reason) < 10:
            fail(422, "reason_missing", "Say why in at least 10 letters. Everyone will see this.")
        answer: Row = {"not_usable": True} if body.not_usable else tasks.read_answer(c, case, body)
        code = answer.get("station")
        if code:
            stations.check(c, case["version_id"], code, body.form_type)
        task, current = tasks.lock_task(c, review_id)
        if not current or task["state"] != "reviewer":
            fail(409, "case_closed", "This case is closed, or the form was replaced.")
        if c.execute(f"SELECT 1 FROM tasks t WHERE id = %(task)s AND {OWN_WORK}",
                     {"task": review_id, "mine": staff["seen_as"]}).fetchone():
            fail(409, "your_own_report", "You marked this form or answered this task yourself, so someone else must decide.")
        saved = c.execute(
            """UPDATE review_cases SET decision = %s, reason = %s, decided_at = clock_timestamp()
               WHERE task_id = %s AND staff_id = %s AND decision IS NULL""",
            (Jsonb(answer), body.reason or "Read from the photo", review_id, staff["id"]),
        ).rowcount
        if not saved:
            fail(409, "already_decided", "You have already decided this case.")
        return conclude(c, task, answer, body.form_type)


def conclude(c: Conn, task: Row, answer: Row, form_type: str | None = None) -> Row:
    """After a decision is saved: accept it if enough reviewers have now decided the same."""
    if task["kind"] == "whole_form" and "not_usable" not in answer and not task["disputed"] and corrected_before(c, task["version_id"]):
        task = task | {"disputed": True}
        c.execute("UPDATE tasks SET disputed = true WHERE id = %s", (task["id"],))
    matching = c.execute(
        f"""SELECT reason FROM review_cases r JOIN staff p ON p.id = r.staff_id
            WHERE NOT p.suspended AND task_id = %s AND decision IS NOT NULL
            AND {same('r.decision')} = {same('%s::jsonb')} ORDER BY decided_at""",
        (task["id"], Jsonb(answer)),
    ).fetchall()
    form_id = c.execute("SELECT form_id FROM form_versions WHERE id = %s", (task["version_id"],)).fetchone()
    if len(matching) < reviewers_needed(c, task["disputed"]):
        audit(c, "reviewer", "review_saved", {"version_id": task["version_id"], "field": task["field"]})
        return {"settled": False}
    why = " / ".join(m["reason"] for m in matching)
    if "not_usable" in answer:
        tasks.close(c, task, "resolved", None, task["answers_needed"])
        settle.reject_version(c, task["version_id"], why, "reviewer")
    elif not settle.settle_task(c, task["id"], answer, "reviewer", why):
        fail(409, "case_closed", "This case is closed, or the form was replaced.")
    if code := answer.get("station"):
        stations.place(c, task["version_id"], code, form_type)
    if form_id and form_id["form_id"]:
        stations.fill(c, form_id["form_id"])
    publish_reasons(c, task, answer)
    audit(c, "reviewer", "review_saved", {"version_id": task["version_id"], "field": task["field"]})
    return {"settled": True}


def publish_reasons(c: Conn, task: Row, answer: Row) -> None:
    """The case is closed: every reviewer's reason goes in the public log, also of those who disagreed. Never who they
    are, or what they decided."""
    for r in c.execute(f"""SELECT reason, {same('decision')} = {same('%s::jsonb')} AS agreed FROM review_cases
                           WHERE task_id = %s AND decision IS NOT NULL ORDER BY decided_at""", (Jsonb(answer), task["id"])).fetchall():
        audit(c, "reviewer", "review_reason", {"version_id": task["version_id"], "field": task["field"], **r})
