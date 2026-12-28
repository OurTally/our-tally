"""What a reviewer did as a volunteer or reader, so that nobody decides on their own work.

A volunteer is only a cookie, and "forget this phone" throws it away. So every call by a signed-in reviewer notes which
volunteer and reporter this browser is, in `staff.seen_as`: the hash of the cookie, and the volunteer's id, which stays.
Another browser cannot be recognised, because volunteers have no accounts. Never shown to anyone."""
from app.db import Conn, Row

STAFF_COOKIE = "staff"

# True when this person marked the form as wrong, or answered the same question about it: also too late, or as part of
# the whole form. `mine` is the staff member's `seen_as`.
OWN_WORK = """(EXISTS (SELECT 1 FROM claims x JOIN tasks o ON o.id = x.task_id WHERE o.version_id = t.version_id
    AND (o.id = t.id OR o.field = t.field OR 'whole_form' IN (o.field, t.field)) AND x.helper_id = ANY(%(mine)s)
    AND (x.answer IS NOT NULL OR x.state = 'flagged'))
  OR EXISTS (SELECT 1 FROM reports p WHERE p.version_id = t.version_id AND p.reporter_sha = ANY(%(mine)s)))"""


def remember(c: Conn, staff: Row, cookies: list[str]) -> list[str]:
    """`staff` has `id` and `seen_as`. Returns `seen_as` with this browser in it."""
    seen: list[str] = staff["seen_as"]
    if set(cookies) <= set(seen):
        return seen
    helpers = c.execute("SELECT id FROM helpers WHERE cookie_sha = ANY(%s)", (cookies,)).fetchall()
    new = sorted({*cookies, *(h["id"] for h in helpers)} - set(seen))
    c.execute("UPDATE staff SET seen_as = seen_as || %s::text[] WHERE id = %s", (new, staff["id"]))
    return seen + new


def remember_before_forgetting(c: Conn, staff_token_sha: str, cookies: list[str]) -> None:
    """A browser is about to forget its volunteer. If a staff member has used it, also in a session that has ended, their
    work as this volunteer stays known: else they could answer, forget the phone, and then review the same number."""
    staff = c.execute("SELECT p.id, p.seen_as FROM staff_sessions s JOIN staff p ON p.id = s.staff_id WHERE s.token_sha = %s",
                      (staff_token_sha,)).fetchone()
    if staff:
        remember(c, staff, cookies)
