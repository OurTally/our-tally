"""Who is signed in as a reviewer or admin."""
import secrets
from typing import Annotated

from fastapi import Depends, Request, Response

from app.auth import sha
from app.db import Conn, Row, tx
from app.limits import network
from app.own_work import STAFF_COOKIE, remember
from app.routes.helpers import cookies
from app.sessions import device
from app.tasks import fail

COOKIE = STAFF_COOKIE
SESSION_HOURS = 12


def open_session(c: Conn, staff_id: str, request: Request, response: Response) -> Row:
    token = secrets.token_urlsafe(32)
    row = c.execute(
        """INSERT INTO staff_sessions (token_sha, staff_id, network_sha, device, expires_at)
           VALUES (%s, %s, %s, %s, now() + make_interval(hours => %s)) RETURNING (SELECT role FROM staff WHERE id = staff_id)""",
        (sha(token), staff_id, network(request), device(request), SESSION_HOURS),
    ).fetchone()
    assert row
    response.set_cookie(COOKIE, token, max_age=SESSION_HOURS * 3600, httponly=True, secure=True, samesite="strict")
    return {"role": row["role"]}


def need_staff(request: Request) -> Row:
    """The signed-in person, from a session that has not ended."""
    with tx() as c:
        person = c.execute(
            """UPDATE staff_sessions s SET last_seen_at = now() FROM staff p WHERE p.id = s.staff_id AND NOT p.suspended
               AND s.token_sha = %s AND s.expires_at > now() AND s.ended_at IS NULL RETURNING p.id, p.role, p.seen_as, s.id AS session""",
            (sha(request.cookies.get(COOKIE, "")),),
        ).fetchone()
        if person:
            person["seen_as"] = remember(c, person, cookies(request))
    return person or fail(401, "sign_in_needed", "Please sign in.")


Staff = Annotated[Row, Depends(need_staff)]


def end_sessions(c: Conn, staff_id: str, session_id: str | None = None) -> int:
    """Close one session, or all of them. The caller writes the audit row."""
    return c.execute(
        """UPDATE staff_sessions SET ended_at = now()
           WHERE staff_id = %s AND ended_at IS NULL AND (%s::text IS NULL OR id = %s)""",
        (staff_id, session_id, session_id),
    ).rowcount
