"""What a person is asked and may type, and how it is read. Blank stays blank: it never becomes a number."""
import re
from typing import Literal, NoReturn

from pydantic import BaseModel, Field

from app import settle
from app.db import Conn, Row
from app.errors import Problem

Mark = Literal["written", "blank", "dash_only", "unreadable"]
LABELS = {
    "total": "Total in the candidate table", "registered": "Registered voters", "rejected": "Rejected votes",
    "objected": "Rejection objected to", "disputed": "Disputed votes", "valid": "Valid votes cast",
}


class Typed(BaseModel):
    """What one person saw in one box."""
    mark: Mark
    as_written: str = Field(default="", max_length=100)


class Answer(BaseModel):
    """One box (`mark`, `as_written`), or every box of a whole form (`fields`)."""
    mark: Mark | None = None
    as_written: str = Field(default="", max_length=100)
    fields: dict[str, Typed] | None = Field(default=None, max_length=300)


def refuse(code: str, message: str) -> NoReturn:
    raise Problem(422, code, message)


def typed_value(kind: str, typed: Typed) -> Row:
    """Turn what a person typed into {as_written, value, mark}. Blank stays blank: it never becomes a number."""
    text = " ".join(typed.as_written.split())
    if typed.mark != "written":
        if text:
            refuse("text_with_mark", "Leave the text empty unless something is written in the box.")
        return {"as_written": "", "value": None, "mark": typed.mark}
    if kind == "detail":
        if not text:
            refuse("nothing_typed", "Type what you see, or choose blank.")
        return {"as_written": text, "value": None, "mark": "written"}
    digits = re.sub(r"[\s,_–—-]", "", text)
    if not re.fullmatch(r"[0-9]{15}" if kind == "station" else r"[0-9]{1,9}", digits):
        refuse("not_a_number", "Type only the digits you see.")
    if kind == "station":
        return {"as_written": digits, "value": None, "mark": "written"}
    return {"as_written": text, "value": int(digits), "mark": "written"}


def read_answer(c: Conn, task: Row, body: Answer) -> dict[str, Row]:
    """Check an answer against its task and return it as {field: {as_written, value, mark}}."""
    if task["kind"] == "whole_form":
        if not body.fields or set(body.fields) != set(settle.vote_fields(c, task["version_id"])):
            refuse("fields_missing", "Fill in every box, or mark it blank.")
        return {field: typed_value("number", typed) for field, typed in body.fields.items()}
    if body.mark is None or body.fields is not None:
        refuse("mark_missing", "Say whether the box is written, blank, only a dash, or unreadable.")
    return {task["field"]: typed_value(task["kind"], Typed(mark=body.mark, as_written=body.as_written))}


def candidate_names(c: Conn, version_id: str) -> dict[str, str]:
    rows = c.execute(
        """SELECT k.ballot_order, k.name FROM form_versions v JOIN forms f ON f.id = v.form_id
           JOIN candidates k ON k.seat_id = f.seat_id WHERE v.id = %s""",
        (version_id,),
    )
    return {f"candidate_{r['ballot_order']}": r["name"] for r in rows}


def label(field: str, names: dict[str, str]) -> str:
    if field.startswith("candidate_"):
        number = f"Candidate {field.removeprefix('candidate_')}"
        return f"{number}: {names[field]}" if field in names else number
    return LABELS.get(field, field.removeprefix("detail_").replace("_", " ").capitalize())
