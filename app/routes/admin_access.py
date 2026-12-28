"""Who may use the admin calls, and the written reason that every change needs."""
from typing import Annotated

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.db import Row
from app.staff_sessions import Staff
from app.tasks import fail

# Spaces are taken away before the length is checked.
PublicReason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=500), Field(description="Public")]


def need_admin(staff: Staff) -> Row:
    if staff["role"] != "admin":
        fail(403, "admins_only", "Only an admin can do this.")
    return staff


Admin = Annotated[Row, Depends(need_admin)]


class Reason(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: PublicReason
