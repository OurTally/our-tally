"""Admin work on people: roles, suspending, and the list of visits."""
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from app import abuse, suspend, tasks
from app.db import Conn, Row, audit, tx
from app.routes.admin_access import Admin, PublicReason, Reason
from app.staff_sessions import end_sessions
from app.tasks import fail

router = APIRouter()
PAGE = 100


class Person(Reason):
    role: Literal["reviewer", "admin"] | None = None
    suspended: bool | None = None


def suspend_helper(c: Conn, helper_id: str, reason: str) -> Row:
    """Stop counting a helper, without telling them, and check the results that relied on them again."""
    tasks.lock_helper(c, helper_id)
    c.execute("UPDATE helpers SET suspended = true, recheck_due = true WHERE id = %s", (helper_id,))
    recheck = suspend.check_again(c, suspend.BY_VOLUNTEER, helper_id, suspend.BATCH)  # the first few now; a job opens the rest
    dropped = tasks.discount(c, helper_id)
    audit(c, "admin", "helper_suspended", {"answers_no_longer_counted": dropped, "results_to_recheck": len(recheck), "reason": reason})
    return {"suspended": True, "answers_no_longer_counted": dropped, "recheck": recheck}


@router.patch("/admin/people/{person_id}")
def change_person(person_id: str, body: Person, admin: Admin) -> Row:
    """Change a staff member's role, or suspend a staff member or helper and check their work again."""
    with tx() as c:
        if c.execute("SELECT 1 FROM helpers WHERE id = %s", (person_id,)).fetchone():
            if body.role or body.suspended is None:
                fail(422, "helpers_have_no_role", "A helper can only be suspended or allowed back.")
            if body.suspended:
                return suspend_helper(c, person_id, body.reason)
            c.execute("UPDATE helpers SET suspended = false WHERE id = %s", (person_id,))
            audit(c, "admin", "helper_allowed_back", {"reason": body.reason})
            return {"suspended": False}
        if person_id == admin["id"]:
            fail(409, "not_yourself", "Ask another admin to change your own account.")
        old = c.execute("SELECT role, suspended FROM staff WHERE id = %s FOR UPDATE", (person_id,)).fetchone()
        if not old:
            fail(404, "not_found", "No such person.")
        new = {k: v for k, v in (("role", body.role), ("suspended", body.suspended)) if v is not None and v != old[k]}
        after = old | new
        c.execute("UPDATE staff SET role = %s, suspended = %s WHERE id = %s", (after["role"], after["suspended"], person_id))
        recheck: list[Row] = []
        if after["suspended"]:
            end_sessions(c, person_id)
            c.execute("UPDATE staff SET invite_sha = NULL, invite_expires = NULL WHERE id = %s", (person_id,))
            suspend.restore_files(c, person_id)
            recheck = suspend.check_again(c, suspend.BY_REVIEWER, person_id)
        audit(c, "admin", "staff_changed", {"old": old, "new": after, "reason": body.reason})
    return {**after, "recheck": recheck}


HELPER_SESSIONS = """
  SELECT s.id, s.helper_id, s.device, left(s.network_sha, 10) AS network, left(s.agent_sha, 10) AS browser,
    s.started_at, s.last_seen_at, h.trusted, h.suspended, h.known_right, h.known_wrong,
    (SELECT count(*) FROM claims k WHERE k.session_id = s.id AND k.state = 'answered') AS answers,
    (SELECT count(DISTINCT o.helper_id) FROM helper_sessions o WHERE o.network_sha = s.network_sha) AS helpers_on_network
  FROM helper_sessions s JOIN helpers h ON h.id = s.helper_id"""
STAFF_SESSIONS = """
  SELECT s.id, s.staff_id, p.handle, p.role, s.device, left(s.network_sha, 10) AS network, s.started_at, s.last_seen_at,
    s.expires_at, s.ended_at FROM staff_sessions s JOIN staff p ON p.id = s.staff_id"""


@router.get("/admin/sessions")
def sessions(
    admin: Admin, kind: Literal["helper", "staff"] = "helper", network: str | None = None,
    cursor: Annotated[str | None, Query(max_length=100)] = None,
) -> Row:
    """Visits, newest first. `network` is the short code shown in this list."""
    listed = HELPER_SESSIONS if kind == "helper" else STAFF_SESSIONS
    found = re.fullmatch(r"(\d{1,17})_(ses_\w+)", cursor or "", re.ASCII)
    micros, last = found.groups() if found else ("0", "")
    with tx() as c:
        audit(c, "admin", "sessions_viewed", {"kind": kind})  # every page, and also a try with a made-up cursor
        good = cursor is None or c.execute(
            f"""SELECT 1 FROM ({listed}) q WHERE id = %s AND (extract(epoch FROM started_at) * 1000000)::bigint = %s::bigint""",
            (last, micros)).fetchone()
        rows = c.execute(
            f"""SELECT *, (extract(epoch FROM started_at) * 1000000)::bigint AS n
                FROM ({listed}) q
                WHERE (%(network)s::text IS NULL OR network = %(network)s) AND (%(last)s = ''
                  OR ((extract(epoch FROM started_at) * 1000000)::bigint, id) < (%(micros)s::bigint, %(last)s))
                ORDER BY n DESC, id DESC LIMIT %(page)s""",
            {"network": network, "last": last, "micros": micros, "page": PAGE}).fetchall()
    if not good:
        fail(422, "wrong_cursor", "This cursor is not from this list. Start again without one.")
    after = f"{rows[-1]['n']}_{rows[-1]['id']}" if len(rows) == PAGE else None
    return {"sessions": [{k: v for k, v in r.items() if k != "n"} for r in rows], "next_cursor": after}


@router.delete("/admin/sessions/{session_id}")
def end_session(session_id: str, admin: Admin, reason: Annotated[PublicReason, Query()]) -> Row:
    """Sign a staff member out, or suspend the helper this visit belongs to."""
    with tx() as c:
        visit = c.execute("SELECT helper_id FROM helper_sessions WHERE id = %s", (session_id,)).fetchone()
        if visit:
            return suspend_helper(c, visit["helper_id"], reason)
        staff = c.execute("SELECT staff_id FROM staff_sessions WHERE id = %s", (session_id,)).fetchone()
        if not staff or not end_sessions(c, staff["staff_id"], session_id):
            fail(404, "not_found", "No such open session.")
        audit(c, "admin", "staff_session_ended", {"reason": reason})
    return {"ended": True}


@router.get("/admin/suspects")
def suspects(admin: Admin, since: Annotated[str, Query(pattern=r"^[1-9]\d{0,2} (minutes?|hours?|days?)$")] = "1 day") -> Row:
    """Sessions with warning signs, to look at. Nobody is suspended by this list."""
    with tx() as c:
        return {"suspects": abuse.suspects(c, since)}
