"""Staff find forms by a word in the officer's remarks."""
from typing import Annotated

from fastapi import APIRouter
from pydantic import StringConstraints

from app.db import Row, tx
from app.remarks import READ, public
from app.staff_sessions import Staff

router = APIRouter()
MOST = 100


@router.get("/staff/remarks")
def with_word(staff: Staff, word: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)], election: str | None = None) -> Row:
    """The newest 100 forms whose remarks have this word or part of a word; capitals do not matter. Only remarks that the
    form's own page shows: a reviewer may have a question about any other. The text comes from a photo, so show it as text."""
    with tx() as c:
        rows = c.execute(
            f"""SELECT f.id AS form_id, f.election_id, f.form_type, s.office, st.centre_name AS name, st.stream, m.*
                FROM forms f JOIN form_versions v ON v.id = f.current_version_id JOIN seats s ON s.id = f.seat_id
                JOIN stations st ON st.id = f.station_id CROSS JOIN {READ} m
                WHERE (%(e)s::text IS NULL OR f.election_id = %(e)s)
                  AND strpos(lower(m.as_written), lower(%(word)s)) > 0 ORDER BY m.at DESC, f.id LIMIT %(most)s""",
            {"e": election, "word": word, "most": MOST + 1}).fetchall()
    return {"more": len(rows) > MOST, "items": [{
        "form_id": r["form_id"], "election_id": r["election_id"], "form_type": r["form_type"], "seat": r["office"],
        "station": {"name": r["name"], "stream": r["stream"]}, "remarks": public(r)} for r in rows[:MOST]]}
