"""The volunteer leaderboard. The rules are in app/leaderboard.py. The page itself is /leaderboard, in web.py."""
from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from app import leaderboard
from app.db import Row, tx
from app.limits import limit, network
from app.routes.helpers import find_helper, helper_doing, phone

router = APIRouter()


class Name(BaseModel):
    name: str = Field(max_length=200, description="2 to 20 letters, digits and spaces")


@router.get("/leaders")
def show(request: Request, response: Response) -> Row:
    """How many numbers volunteers read, the first ten who chose a name, and your own row if you did."""
    limit("read", request, phone(request))
    helper = find_helper(request)
    response.headers["Cache-Control"] = "private, no-store"  # `you` is different for everyone
    with tx() as c:
        return leaderboard.board(c, helper) | leaderboard.notice(c, helper)


@router.put("/helpers/me/name", status_code=204)
def join(body: Name, helper: Annotated[str, helper_doing("name")]) -> None:
    """Choose a name for the leaderboard, or another one. Everyone can see it."""
    with tx() as c:
        leaderboard.join(c, helper, body.name)


@router.delete("/helpers/me/name", status_code=204)
def leave(helper: Annotated[str, helper_doing("read")]) -> None:
    """Take your name off the leaderboard."""
    with tx() as c:
        leaderboard.leave(c, helper)


@router.post("/leaders/{name_id}/report")
def report(name_id: str, request: Request) -> Row:
    """Say that a name should not be there. Staff decide. The reply is always the same."""
    limit("name_report", request, phone(request))
    with tx() as c:
        leaderboard.report(c, name_id, network(request))
    return {"received": True}
