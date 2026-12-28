"""What a reading job needs to know about its form, and whether it may still change it."""
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from psycopg.types.json import Jsonb

from app import settle
from app.db import Conn, Row, tx


@dataclass(frozen=True)
class Form:
    version_id: str
    generation: int
    status: str
    sha256: str
    storage_key: str
    media_type: str
    fetched_at: datetime
    prep: Row
    form_type: str  # empty until the file is matched to a form
    office: str
    station_code: str
    register: int | None
    names: dict[str, str]  # {field: candidate's name}, in ballot order
    fields: list[str]
    held_on: date | None = None


def load(version_id: str, generation: int, statuses: Iterable[str]) -> Form | None:
    """None when there is nothing to do: the form was replaced, rejected, restarted, has already moved on, or its seat is
    not open yet. When the seat opens, the form gets a new job."""
    with tx() as c:
        r = c.execute(
            """SELECT v.*, f.form_type, f.current_version_id, f.seat_id, e.office::text AS office, e.opened_at, s.code, s.registered_voters, l.held_on
               FROM form_versions v LEFT JOIN forms f ON f.id = v.form_id LEFT JOIN seats e ON e.id = f.seat_id
               LEFT JOIN stations s ON s.id = f.station_id LEFT JOIN elections l ON l.id = f.election_id WHERE v.id = %s""",
            (version_id,),
        ).fetchone()
        if not r or r["generation"] != generation or r["votes_status"] not in statuses:
            return None
        if r["form_id"] and not r["opened_at"]:
            return None
        if (r["failed_reason"] or "").startswith(settle.NOT_USABLE) or (r["form_id"] and r["current_version_id"] != version_id):
            return None
        people = c.execute("SELECT ballot_order, name FROM candidates WHERE seat_id = %s ORDER BY ballot_order", (r["seat_id"],))
        names = {f"candidate_{p['ballot_order']}": p["name"] for p in people}
        fields = settle.vote_fields(c, version_id)
    return Form(version_id, generation, r["votes_status"], r["sha256"], r["storage_key"], r["media_type"], r["fetched_at"], r["prep"],
                r["form_type"] or "", (r["office"] or "").replace("_", " "), r["code"] or "", r["registered_voters"], names, fields,
                r["held_on"])


def still(c: Conn, form: Form, moved_on_is_fine: bool = False) -> Row | None:
    """Lock the form. None if it was replaced, rejected, restarted or moved on since this job loaded it: just stop."""
    v = settle.lock_version(c, form.version_id)
    if v is None or v["generation"] != form.generation or (v["votes_status"] != form.status and not moved_on_is_fine):
        return None
    return None if (v["failed_reason"] or "").startswith(settle.NOT_USABLE) else v


def note(c: Conn, form: Form, **facts: Any) -> None:
    """Add to `prep`. The form must be locked."""
    c.execute("UPDATE form_versions SET prep = prep || %s WHERE id = %s", (Jsonb(facts), form.version_id))


def flag(c: Conn, version_id: str, name: str) -> None:
    c.execute("UPDATE form_versions SET flags = flags || %s::text WHERE id = %s AND NOT %s = ANY(flags)", (name, version_id, name))
