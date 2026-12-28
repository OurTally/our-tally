"""Putting a file on the right form once its station has been decided.

People can place a file that never had a station. Moving a form that is already counted takes a reviewer: app.settle
rejects it where it was, then it goes to the form it belongs to and is read again there. If that station already has a
form, nothing is swapped blindly: a reviewer checks the form that is there, and the file waits. When a form is sent
away, a file waiting for that station takes its place."""
from typing import Any

from app import settle
from app.db import Conn, Row, audit
from app.errors import Problem

SLOTS = """SELECT e.id AS election_id, s.id AS seat_id, st.id AS station_id, s.station_form_type AS form_type, s.opened_at
  FROM stations st JOIN elections e ON e.id = st.election_id
  JOIN areas w ON w.id = st.ward_id JOIN areas co ON co.id = w.parent_id JOIN areas cy ON cy.id = co.parent_id
  JOIN seats s ON s.election_id = e.id AND s.area_id IN (w.id, co.id, cy.id, cy.parent_id)
  WHERE st.code = %(code)s AND (%(form_type)s::text IS NULL OR s.station_form_type = %(form_type)s)
  AND CASE WHEN %(election)s::text IS NULL THEN e.status = 'open' ELSE e.id = %(election)s END"""


def _slots(c: Conn, version_id: str, code: str, form_type: str | None) -> list[Row]:
    """The seats and stations this code can mean. A file keeps the election and form type of the form it came from;
    one that never had a form is looked up in open elections, by the form type in its file name if there is one."""
    v = c.execute(
        """SELECT f.election_id, coalesce(f.form_type, upper(substring(v.source_url FROM '[Ff](3[4-9][Aa])-'))) AS form_type
           FROM form_versions v LEFT JOIN forms f ON f.id = v.form_id WHERE v.id = %s""", (version_id,)).fetchone()
    assert v
    return c.execute(SLOTS, {"code": code, "form_type": v["form_type"] or form_type, "election": v["election_id"]}).fetchall()


def _form_at(c: Conn, slot: Row) -> Row:
    """The form for a slot, created if this is its first file."""
    c.execute("""INSERT INTO forms (election_id, seat_id, form_type, station_id)
                 VALUES (%(election_id)s, %(seat_id)s, %(form_type)s, %(station_id)s) ON CONFLICT DO NOTHING""", slot)
    form = c.execute("""SELECT id, current_version_id FROM forms WHERE seat_id = %(seat_id)s AND station_id = %(station_id)s
                        FOR NO KEY UPDATE""", slot).fetchone()
    assert form
    return form


def _has_form(c: Conn, version_id: str) -> bool:
    row = c.execute("SELECT form_id FROM form_versions WHERE id = %s", (version_id,)).fetchone()
    return bool(row and row["form_id"])


def check(c: Conn, version_id: str, station: Row, form_type: str | None) -> None:
    """Refuse a reviewer's station that cannot be used, and lock both forms in a fixed order before anything changes."""
    if station["mark"] != "written":
        return  # nobody can tell the station: the form is not counted
    slots = _slots(c, version_id, station["as_written"], form_type)
    if not slots:
        raise Problem(422, "unknown_station", "No station in the register has this code. Check it, or say the form is not usable.")
    if len(slots) > 1:
        raise Problem(422, "form_type_needed", "This station has several forms. Say which type this is, such as 34A.")
    if not slots[0]["opened_at"] and _has_form(c, version_id):  # it was read already, and nothing read may come to this seat
        raise Problem(409, "seat_not_open", "That form's seat is not open yet, so this file cannot be moved there now.")
    c.execute("""SELECT 1 FROM forms WHERE (seat_id = %s AND station_id = %s) OR id = (SELECT form_id FROM form_versions WHERE id = %s)
                 ORDER BY id FOR NO KEY UPDATE""", (slots[0]["seat_id"], slots[0]["station_id"], version_id))


def place(c: Conn, version_id: str, station: Row, form_type: str | None) -> None:
    """After the station was decided and app.settle has saved it: put the file on that station's form."""
    if settle.is_current(c, version_id) or station["mark"] != "written":
        return
    slots = _slots(c, version_id, station["as_written"], form_type)
    if len(slots) != 1 or (not slots[0]["opened_at"] and _has_form(c, version_id)):
        return
    form = _form_at(c, slots[0])
    if form["current_version_id"] is None:
        _put(c, form["id"], version_id)
    elif form["current_version_id"] != version_id:
        _review_station(c, form["current_version_id"])


def _put(c: Conn, form_id: str, version_id: str) -> None:
    had_form = _has_form(c, version_id)
    settle.make_current(c, form_id, version_id)  # reads it again, if it had another form before
    if not had_form:
        settle.reprocess(c, version_id, "matched to its station")


def _review_station(c: Conn, version_id: str) -> None:
    """Two files name one station: a reviewer looks at the one that is counted, unless a reviewer already confirmed it."""
    if c.execute("""SELECT 1 FROM field_results WHERE version_id = %s AND field = 'station' AND settled_by = 'reviewer'
                    AND NOT under_review""", (version_id,)).fetchone():
        return
    task = settle.open_task(c, version_id, "station", "station", "doubt")
    moved = c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s AND state = 'open'", (task,)).rowcount
    if moved:
        c.execute("UPDATE claims SET state = 'not_needed' WHERE task_id = %s AND state = 'active'", (task,))
        audit(c, "system", "sent_to_reviewer", {"version_id": version_id, "field": "station"})


# A file waits for a form when its decided station is that form's, but it was never on that form. One a reviewer found
# not usable on its own station is on that form already, so it never comes back.
WAITING = """SELECT v.id, v.storage_key, v.media_type, v.prep FROM forms f JOIN stations s ON s.id = f.station_id
  JOIN field_results r ON r.field = 'station' AND r.mark = 'written' AND r.as_written = s.code
  JOIN form_versions v ON v.id = r.version_id LEFT JOIN forms old ON old.id = v.form_id
  WHERE f.id = %s AND v.form_id IS DISTINCT FROM f.id AND old.current_version_id IS DISTINCT FROM v.id
  AND CASE WHEN old.id IS NOT NULL THEN old.election_id = f.election_id AND old.form_type = f.form_type
    ELSE coalesce(v.failed_reason, '') NOT LIKE 'not usable: %%'
      AND coalesce(upper(substring(v.source_url FROM '[Ff](3[4-9][Aa])-')), f.form_type) = f.form_type END
  ORDER BY v.fetched_at DESC, v.id LIMIT 1"""


def waiting_for(c: Conn, version_id: str) -> Any:
    """A file waiting for the place this version holds."""
    row = c.execute("SELECT form_id FROM form_versions WHERE id = %s", (version_id,)).fetchone()
    return c.execute(WAITING, (row["form_id"],)).fetchone() if row and row["form_id"] else None


def fill(c: Conn, form_id: str) -> None:
    """If this form lost its file, give it the one that was waiting for it."""
    form = c.execute("SELECT current_version_id FROM forms WHERE id = %s", (form_id,)).fetchone()
    other = c.execute(WAITING, (form_id,)).fetchone() if form and form["current_version_id"] is None else None
    if other:
        _put(c, form_id, other["id"])
