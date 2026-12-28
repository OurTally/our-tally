"""Which form each uploaded file belongs to, and which file of a form is the current one."""
import logging
import re
from datetime import datetime
from urllib.parse import unquote, urlsplit

from app import settle
from app.db import Conn, Row, audit, tx
from app.errors import Problem
from app.limits import keyed
from app.swapped import was_moved
from app.waiting import not_open, queue_held

log = logging.getLogger("ourtally")
FILE_NAME = re.compile(r"F(3[4-9][A-D])-(\d{3})-(\d{3})-(\d{4})-(\d{3})-(\d{2})\.(?:PDF|JPE?G|PNG)", re.ASCII | re.IGNORECASE)

STATION_SLOT = """
  SELECT s.id AS seat_id, st.id AS station_id, NULL::bigint AS area_id,
    EXISTS (SELECT 1 FROM candidates WHERE seat_id = s.id) AS ready FROM stations st
  JOIN areas w ON w.id = st.ward_id JOIN areas co ON co.id = w.parent_id JOIN areas cy ON cy.id = co.parent_id
  JOIN seats s ON s.election_id = st.election_id AND s.area_id IN (w.id, co.id, cy.id, cy.parent_id)
  WHERE st.election_id = %(e)s AND st.code = %(code)s AND s.station_form_type = %(a_form)s"""
AREA_SLOT = """
  WITH RECURSIVE up AS (
    SELECT id, kind, code, parent_id, id AS area_id FROM areas
      WHERE election_id = %(e)s AND kind = %(kind)s::area_kind AND code = %(code)s
    UNION ALL SELECT a.id, a.kind, a.code, a.parent_id, up.area_id FROM areas a JOIN up ON a.id = up.parent_id)
  SELECT s.id AS seat_id, NULL::bigint AS station_id, up.area_id,
    EXISTS (SELECT 1 FROM candidates WHERE seat_id = s.id) AS ready FROM seats s JOIN up ON s.area_id = up.id
  WHERE s.station_form_type = %(a_form)s AND NOT EXISTS (SELECT 1 FROM up
    WHERE (kind = 'county' AND code <> %(county)s) OR (kind = 'constituency' AND code <> %(constituency)s))"""


def find_slot(c: Conn, election_id: str, url: str) -> Row | None:
    """The seat, and the station or area, named by an IEBC file name, if exactly one fits.
    `ready` is false while the seat has no candidates: a form would lock its candidate list."""
    name = FILE_NAME.fullmatch(unquote(urlsplit(url).path).rpartition("/")[2])
    if not name:
        return None
    form_type, county, constituency, ward, centre, stream = name.groups()
    form_type = form_type.upper()
    args: Row = {"e": election_id, "a_form": form_type[:2] + "A", "county": county, "constituency": constituency}
    if form_type.endswith("A"):
        found = c.execute(STATION_SLOT, {**args, "code": "".join(name.groups()[1:])}).fetchall()
    elif centre + stream != "00000":
        return None
    else:
        levels = (("ward", ward), ("constituency", constituency), ("county", county))
        kind, code = next(((k, v) for k, v in levels if int(v)), ("country", "000"))
        found = c.execute(AREA_SLOT, {**args, "kind": kind, "code": code}).fetchall()
    return {**found[0], "form_type": form_type} if len(found) == 1 else None


# The same file sent twice at once: the second waits here, then finds the first.
FILE_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('upload:' || %s, 0))"


def link(c: Conn, version_id: str, election_id: str, slot: Row, fetched_at: datetime, opens: bool = True) -> str:
    """Attach a version to its form. It becomes the current one if it opens and was seen later than the others."""
    args = {**slot, "e": election_id}
    c.execute("""INSERT INTO forms (election_id, seat_id, form_type, station_id, area_id)
                 VALUES (%(e)s, %(seat_id)s, %(form_type)s, %(station_id)s, %(area_id)s) ON CONFLICT DO NOTHING""", args)
    form = c.execute(f"SELECT id FROM forms WHERE {SAME_SLOT} FOR NO KEY UPDATE", args).fetchone()
    assert form
    if opens and _newest(c, form["id"], version_id, fetched_at):
        settle.make_current(c, form["id"], version_id)
    else:
        c.execute("UPDATE form_versions SET form_id = %s WHERE id = %s", (form["id"], version_id))
    return str(form["id"])


SAME_SLOT = """seat_id = %(seat_id)s AND form_type = %(form_type)s
  AND station_id IS NOT DISTINCT FROM %(station_id)s::bigint AND area_id IS NOT DISTINCT FROM %(area_id)s::bigint"""


def _newest(c: Conn, form_id: str, version_id: str, fetched_at: datetime) -> bool:
    """Was this version seen later than every other version of the form, rejected ones included?
    A file that cannot be opened does not stand in the way."""
    return c.execute(
        """SELECT 1 FROM form_versions v LEFT JOIN sightings s ON s.version_id = v.id
           WHERE v.form_id = %s AND v.id <> %s AND NOT 'cannot_be_opened' = ANY(v.flags)
             AND greatest(v.fetched_at, s.fetched_at) >= %s LIMIT 1""",
        (form_id, version_id, fetched_at)).fetchone() is None


def seen_again(c: Conn, version_id: str, url: str, fetched_at: datetime, election_id: str | None) -> None:
    """A file we already have was published again. An old or repeated sighting changes nothing."""
    v = c.execute(
        """SELECT v.form_id, v.failed_reason, f.election_id,
             %s > (SELECT max(fetched_at) FROM sightings WHERE version_id = v.id) AS newer
           FROM form_versions v LEFT JOIN forms f ON f.id = v.form_id WHERE v.id = %s""",
        (fetched_at, version_id)).fetchone()
    assert v
    election = election_id or v["election_id"]
    if v["newer"] is False or not election or not check_election(c, election):
        return
    if not (v["failed_reason"] or "").startswith(settle.NOT_USABLE) and (slot := find_slot(c, election, url)):
        _place(c, version_id, v["form_id"], url, fetched_at, election, slot)


def _place(c: Conn, version_id: str, form_id: str | None, url: str, at: datetime, election_id: str, slot: Row) -> None:
    """Link a file that was waiting, go back to an earlier file, or notice that two places have the same file."""
    if form_id is None:
        link(c, version_id, election_id, slot, at)
        settle.reprocess(c, version_id, "matched to its station")  # it was read before we knew its candidates
    elif c.execute(f"SELECT 1 FROM forms WHERE id = %(f)s AND {SAME_SLOT}", {**slot, "f": form_id}).fetchone():
        c.execute("SELECT 1 FROM forms WHERE id = %s FOR NO KEY UPDATE", (form_id,))
        if _newest(c, form_id, version_id, at):
            settle.make_current(c, form_id, version_id)  # it reads the form again if its votes were not settled
    elif not was_moved(c, version_id):
        _two_places(c, version_id, url)


def _two_places(c: Conn, version_id: str, url: str) -> None:
    """One file cannot be the form of two stations. It stays with the first, and a person looks. Once per address."""
    if c.execute("""SELECT 1 FROM audit_log WHERE action = 'same_file_two_stations'
                    AND detail->>'version_id' = %s AND detail->>'source_url' = %s""", (version_id, url)).fetchone():
        return
    waits = not_open(c, version_id)  # then it is asked when the seat opens
    settle.lock_version(c, version_id)
    c.execute("""UPDATE form_versions SET flags = array_append(flags, 'same_file_two_stations')
                 WHERE id = %s AND NOT 'same_file_two_stations' = ANY(flags)""", (version_id,))
    if not waits:
        _ask_about_place(c, version_id)
    audit(c, "service account", "same_file_two_stations", {"version_id": version_id, "source_url": url})


def _ask_about_place(c: Conn, version_id: str) -> None:
    """A form that nothing has read yet is still read first, or nobody would compare its printed code with its place."""
    before = settle.lock_version(c, version_id)
    settle.open_task(c, version_id, "whole_form", "whole_form", "doubt")
    if before and before["votes_status"] == "received":
        c.execute("UPDATE form_versions SET votes_status = 'received' WHERE id = %s", (version_id,))


def link_waiting(election_id: str) -> None:
    """After setup adds stations, seats or candidates: link files that were uploaded for this election before those
    existed. Each file has its own transaction, because the audit log stays locked until a transaction ends."""
    with tx() as c:
        waiting = c.execute(  # the election named at upload is in the audit row
            """SELECT v.id, v.sha256 FROM form_versions v JOIN audit_log l ON l.action = 'file_received'
                 AND l.detail->>'version_id' = v.id AND l.detail->>'election_id' = %s
               WHERE v.form_id IS NULL AND NOT starts_with(coalesce(v.failed_reason, ''), %s) ORDER BY v.created_at""",
            (election_id, settle.NOT_USABLE)).fetchall()
    for v in waiting:
        try:
            with tx() as c:
                _link_one(c, election_id, v)
        except Exception:
            log.exception("could not link %s", v["id"])


def _link_one(c: Conn, election_id: str, v: Row) -> None:
    c.execute(FILE_LOCK, (v["sha256"],))
    if not check_election(c, election_id):
        return
    seen = c.execute("SELECT source_url, fetched_at FROM sightings WHERE version_id = %s ORDER BY id", (v["id"],)).fetchall()
    for s in seen:
        now = c.execute("SELECT form_id FROM form_versions WHERE id = %s", (v["id"],)).fetchone()
        slot = find_slot(c, election_id, s["source_url"])
        if now and slot and slot["ready"]:
            _place(c, v["id"], now["form_id"], s["source_url"], s["fetched_at"], election_id, slot)


def check_election(c: Conn, election_id: str) -> bool:
    row = c.execute("SELECT status FROM elections WHERE id = %s FOR SHARE", (election_id,)).fetchone()
    if not row:
        raise Problem(422, "unknown_election", "There is no such election.")
    return bool(row["status"] != "closed")


def disregarded_to_reviewer(c: Conn, version_id: str, who: str, network_sha: str) -> None:
    report = c.execute(
        """INSERT INTO reports (version_id, problem, field, note, reporter_sha, network_sha)
           VALUES (%s, 'wrong_form', 'whole_form', 'IEBC marks this form as disregarded.', %s, %s) RETURNING id""",
        (version_id, who, network_sha)).fetchone()
    task_id = settle.open_task(c, version_id, "whole_form", "whole_form", "report")
    if report and task_id:
        c.execute("UPDATE reports SET task_id = %s WHERE id = %s", (task_id, report["id"]))
        c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s AND state = 'open'", (task_id,))
        c.execute("UPDATE claims SET state = 'not_needed' WHERE task_id = %s AND state = 'active'", (task_id,))


def start_reading(c: Conn, seat_ids: list[int], election_id: str | None = None) -> None:
    """These seats have just opened: read the forms that waited, and ask what could not be asked before. `election_id` when
    the election itself has just opened."""
    queue_held(c, seat_ids, election_id)
    flagged = c.execute(
        """SELECT v.id, v.flags FROM forms f JOIN form_versions v ON v.id = f.current_version_id WHERE f.seat_id = ANY(%s)
           AND v.flags && ARRAY['same_file_two_stations', 'iebc_disregarded'] ORDER BY f.id""", (seat_ids,)).fetchall()
    for v in flagged:
        if "same_file_two_stations" in v["flags"]:
            _ask_about_place(c, v["id"])
        if "iebc_disregarded" in v["flags"]:
            disregarded_to_reviewer(c, v["id"], keyed("service:opening"), keyed("service:opening"))
