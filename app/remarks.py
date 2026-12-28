"""What the presiding officer wrote in the comments part of a station form: read once by AI, shown as read, never a number
that counts. It often holds a number in words, so nobody sees it while a number of that form is in doubt."""
from app.db import Conn, Row

REMARKS = "detail_remarks"
# Every vote on the form is settled and nobody is being asked about a doubt in it. An older file of the form waits for the
# same moment, because it may say the same. Known items and random checks by volunteers do not count: their numbers are on the same page, and remarks that
# are missing would tell everyone which forms hold them. Needs `f` (forms).
NOTHING_ASKED = """EXISTS (SELECT 1 FROM form_versions n WHERE n.id = f.current_version_id
  AND n.votes_status IN ('ai_agreed', 'people_confirmed')
  AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.version_id = n.id AND (t.state = 'reviewer' OR t.state = 'open' AND t.reason <> 'audit') AND t.reason <> 'known'))"""
# The newest reading made for this. Needs `v` (form_versions) and `f`.
READ = f"""LATERAL (SELECT x.as_written, x.mark, r.id AS reading, r.created_at AS at FROM readings r
    JOIN reading_values x ON x.reading_id = r.id AND x.field = '{REMARKS}'
  WHERE r.version_id = v.id AND r.generation = v.generation AND r.pass = 'remarks' AND f.station_id IS NOT NULL AND {NOTHING_ASKED}
  ORDER BY r.id DESC LIMIT 1)"""


def remarks_of(c: Conn, versions: list[str]) -> dict[str, Row]:
    """The remarks that may be shown now, for each of these files that has them."""
    return {r["version_id"]: r for r in c.execute(
        f"""SELECT v.id AS version_id, m.* FROM form_versions v JOIN forms f ON f.id = v.form_id CROSS JOIN {READ} m
            WHERE v.id = ANY(%s)""", (versions,))}


def public(found: Row | None) -> Row | None:
    """None: not read yet, or not shown now. `mark` is written, blank or unreadable."""
    return {"text": found["as_written"], "mark": found["mark"], "read_by": "ai", "at": found["at"]} if found else None
