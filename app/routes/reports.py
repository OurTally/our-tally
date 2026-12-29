"""The one thing anyone can send without an account: a mark that something is wrong."""
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from app import settle, waiting
from app.auth import cookie_sha
from app.config import settings
from app.db import Conn, Row, tx
from app.errors import Problem
from app.jobs import enqueue
from app.limits import network
from app.routes.reads import counted, reporter_of

router = APIRouter()

TASKS = {"wrong_number": "number", "wrong_station": "station", "wrong_form": "whole_form", "bad_photo": "whole_form",
         "other": "whole_form"}


class Report(BaseModel):
    version_id: Annotated[str, Field(max_length=60, pattern=r"^\w+$")]
    problem: Literal["wrong_number", "wrong_station", "wrong_form", "bad_photo", "other"]
    field: Annotated[str, Field(max_length=60, pattern=r"^\w+$")] | None = None
    note: Annotated[str, Field(max_length=500, pattern=r"^[^\x00]*$")] = ""


@router.post("/reports", dependencies=[counted("report", "report_day")])
def report(body: Report, request: Request, response: Response) -> Row:
    """Say that a number, station, form or photo is wrong. The votes stay counted until someone decides."""
    reporter, helper = reporter_of(request), request.cookies.get("helper")
    if not reporter:
        cookie = secrets.token_urlsafe(32)
        response.set_cookie("reporter", cookie, max_age=365 * 86400, httponly=True, samesite="strict",
                            secure=settings.site_url.startswith("https://"))
        reporter = cookie_sha(cookie)
    with tx() as c:
        save_report(c, body, reporter, network(request), cookie_sha(helper) if helper else None)
    return {"received": True}


def save_report(c: Conn, body: Report, reporter: str, network_sha: str, helper: str | None) -> None:
    if waiting.not_open(c, body.version_id):
        raise Problem(409, "not_open_yet", "This seat is not open yet.")
    version = settle.lock_version(c, body.version_id)
    if version is None or version["form_id"] is None:
        raise Problem(409, "form_replaced", "This form was replaced. Reload the page to see the newest one.")
    kind = TASKS[body.problem]
    field = body.field if kind == "number" else kind
    if field is None or (kind == "number" and field not in settle.vote_fields(c, body.version_id)):
        raise Problem(422, "unknown_field", "Say which number is wrong.")
    saved = c.execute(  # saved before open_task, which counts the reports
        """INSERT INTO reports (version_id, problem, field, note, reporter_sha, network_sha)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT DO NOTHING RETURNING id""",
        (body.version_id, body.problem, field, body.note.strip(), reporter, network_sha)).fetchone()
    if not saved:
        return
    if c.execute("SELECT 1 FROM helpers WHERE cookie_sha = %s AND suspended", (helper,)).fetchone():
        return  # saved and shown like any other mark (see marks_on), but it opens no task and no look by the AI
    task_id = settle.open_task(c, body.version_id, kind, field, "report")
    c.execute(  # on a point already decided, the mark is kept with that decision
        """UPDATE reports SET task_id = coalesce(%s, (SELECT id FROM tasks WHERE version_id = %s AND field = %s
             AND reason = 'report' ORDER BY created_at DESC LIMIT 1)) WHERE id = %s""",
        (task_id, body.version_id, field, saved["id"]))
    # One more look by the AI for each reading of the form. The worker notes `looked_again` when it starts, so a form that
    # needed the second queue before still gets its look. A form that is still being read has its first look coming.
    if task_id and version["votes_status"] in (*settle.COUNTED, "needs_people") and not version["prep"].get("looked_again"):
        enqueue(c, "second_pass", body.version_id, version["generation"])
