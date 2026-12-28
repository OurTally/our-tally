"""How many people came by a shared link, and how many of them then sent a first number. Only totals for a day and a kind of
link: nothing says who opened one, who sent it, or when. Anyone can call this route, so the totals never decide anything."""
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from app.db import Row, tx
from app.limits import limit
from app.routes.helpers import phone
from app.staff_sessions import Staff

router = APIRouter()


class Shared(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["level", "results", "plain"]
    step: Literal["opened", "started"]


@router.post("/shared", status_code=204)
def count(body: Shared, request: Request) -> None:
    """Add one to today's total. The page sends each step at most once per phone and day."""
    limit("shared", request, phone(request))
    with tx() as c:
        c.execute("""INSERT INTO shared_links AS s (day, kind, opened, started)
            VALUES ((now() AT TIME ZONE 'Africa/Nairobi')::date, %(kind)s, (%(step)s = 'opened')::int, (%(step)s = 'started')::int)
            ON CONFLICT (day, kind) DO UPDATE SET opened = s.opened + excluded.opened, started = s.started + excluded.started""",
                  body.model_dump())


@router.get("/staff/shared")
def totals(staff: Staff) -> Row:
    """The last 30 days in Kenya, the newest first. A day or kind without any link is not in the list."""
    with tx() as c:
        return {"items": c.execute("""SELECT day, kind, opened, started FROM shared_links
            WHERE day > (now() AT TIME ZONE 'Africa/Nairobi')::date - 30 ORDER BY day DESC, kind""").fetchall()}
