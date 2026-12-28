"""Staff take bad names off the volunteer leaderboard. They never see what a name answered. Rules: app/leaderboard.py."""
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from app import leaderboard
from app.db import Row, tx
from app.routes.admin import Admin, Reason
from app.routes.staff import Staff

router = APIRouter()
PAGE = 100


class Strike(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Literal["abusive", "real_person", "campaigning", "advert", "other"]
    reset: bool = False


@router.get("/moderation/names")
def names(staff: Staff, cursor: Annotated[int, Query(ge=0, le=10**9)] = 0) -> Row:
    """Names on the leaderboard, the most reported first, and the last 100 that were struck off."""
    with tx() as c:
        rows = leaderboard.names(c, cursor, PAGE + 1)
        return {"names": rows[:PAGE], "next_cursor": cursor + PAGE if len(rows) > PAGE else None, "struck": leaderboard.struck(c)}


@router.post("/moderation/names/{name_id}/strike")
def strike(name_id: str, body: Strike, staff: Staff) -> Row:
    """Take a name off at once, for good. With `reset`, that phone also starts again from zero."""
    with tx() as c:
        leaderboard.strike(c, name_id, staff, body.reason, body.reset)
    return {"struck": True, "reset": body.reset}


@router.post("/moderation/names/{name_id}/undo")
def undo(name_id: str, body: Reason, admin: Admin) -> Row:
    """Let a struck name be chosen again. A reset stays: progress does not come back."""
    with tx() as c:
        was_reset = leaderboard.undo(c, name_id, admin, body.reason)
    return {"undone": True, "progress_stays_reset": was_reset}
