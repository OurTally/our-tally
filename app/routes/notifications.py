"""Turning invitations on and off for this phone. app/invitations.py sends them."""
from datetime import time
from typing import Annotated

from fastapi import APIRouter, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app.db import Row, tx
from app.invitations import public_key, push_host
from app.limits import limit
from app.routes.helpers import helper_doing, phone
from app.sessions import touch
from app.tasks import fail

router = APIRouter()


class Keys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class Subscription(BaseModel):
    endpoint: str = Field(max_length=1000)
    keys: Keys


class Quiet(BaseModel):
    """Nairobi time. No messages between these hours, and no more than `per_day`. Never at night, unless `nights`."""
    quiet_from: time = time(22)
    quiet_to: time = time(7)
    per_day: int = Field(default=2, ge=1, le=4)
    nights: bool = False


class Invite(Quiet):
    subscription: Subscription


@router.get("/notifications/key")
def notifications_key(request: Request) -> Row:
    """The public key a browser needs to subscribe."""
    limit("read", request, phone(request))
    return {"public_key": public_key() or fail(404, "not_set_up", "Invitations are not set up.")}


@router.post("/notifications")
def notifications_on(body: Invite, helper: Annotated[str, helper_doing("notifications")], request: Request) -> Row:
    if not push_host(body.subscription.endpoint):
        fail(422, "unknown_push_service", "This browser's message service is not supported.")
    save_notifications(request, helper, body.subscription.model_dump(), body)
    return {"on": True}


@router.patch("/notifications")
def notifications_change(body: Quiet, helper: Annotated[str, helper_doing("notifications")], request: Request) -> Row:
    with tx() as c:
        row = c.execute("SELECT push, quiet FROM helpers WHERE id = %s", (helper,)).fetchone()
    if not row or not row["push"]:
        fail(404, "not_on", "Invitations are not turned on for this phone.")
    save_notifications(request, helper, row["push"], Quiet(**{**row["quiet"], **body.model_dump(exclude_unset=True)}))
    return {"on": True}


@router.delete("/notifications", status_code=204)
def notifications_off(helper: Annotated[str, helper_doing("notifications")], request: Request) -> None:
    save_notifications(request, helper, None, None)


def save_notifications(request: Request, helper: str, push: Row | None, quiet: Quiet | None) -> None:
    hours = quiet.model_dump(mode="json", include={"quiet_from", "quiet_to", "per_day", "nights"}) if quiet else None
    with tx() as c:
        touch(c, request, helper)
        c.execute("UPDATE helpers SET push = %s, quiet = %s WHERE id = %s",
                  (Jsonb(push) if push else None, Jsonb(hours) if hours else None, helper))
