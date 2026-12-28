"""The number of the newest results of each seat: the place in the change log of its last public change. It only grows, and
is the same in every process and after a restart. It says that there is something new, never what."""
import time
from threading import Lock

from app.db import tx
from app.totals import CHANGES, FILES

SINCE = f"""WITH l AS (SELECT * FROM audit_log WHERE seq > %s AND seq <= %s)
  SELECT seat_id, max(seq) AS number FROM (
    SELECT f.seat_id, l.seq FROM l LEFT JOIN form_versions v ON v.id = l.detail->>'version_id'
      JOIN forms f ON f.id = coalesce(l.detail->>'form_id', v.form_id)  -- a file may have moved to another form since
      WHERE l.action IN {CHANGES} AND f.station_id IS NOT NULL
    UNION ALL SELECT (l.detail->>'seat_id')::bigint, l.seq FROM l WHERE l.action = 'totals_corrected'
    UNION ALL SELECT s.id, l.seq FROM l JOIN seats s ON s.election_id = l.detail->>'election_id' WHERE l.action = 'setup_saved'
  ) changed GROUP BY 1"""
NEWEST = f"""SELECT coalesce(max(seq), 0) AS number, EXISTS (SELECT 1 FROM seats WHERE id = %(seat)s) AS known FROM (
    SELECT seq FROM audit_log WHERE detail->>'version_id' IN ({FILES}) AND action IN {CHANGES}
    -- A file that left the seat: before that it was said to be not usable, with the form it had here.
    UNION ALL SELECT seq FROM audit_log WHERE detail ? 'form_id' AND action IN {CHANGES}
      AND detail->>'form_id' IN (SELECT id FROM forms WHERE seat_id = %(seat)s AND station_id IS NOT NULL)
    UNION ALL SELECT seq FROM audit_log WHERE action = 'setup_saved'
      AND detail->>'election_id' = (SELECT election_id FROM seats WHERE id = %(seat)s)) changed"""
BACK = 200_000  # rows read again at the start, so that few seats need `NEWEST`
_numbers: dict[int, tuple[int, float]] = {}  # seat: (number, when this process saw it)
_seen: int | None = None  # how far this process has read the change log. None: nobody reads it here
_lock = Lock()


def look(start: bool = False) -> None:
    """Read what is new in the change log. One process calls this once a second, whoever is watching. Rows get their place
    one transaction at a time (db/schema/6_log.sql), so none can appear behind the last one."""
    global _seen
    with tx() as c:
        row = c.execute("SELECT max(seq) AS seq FROM audit_log").fetchone()
        last = (row and row["seq"]) or 0
        if start or _seen is None:
            with _lock:
                _numbers.clear()
                _seen = max(0, last - BACK)
        if last > _seen:
            new = c.execute(SINCE, (_seen, last)).fetchall()
            with _lock:
                _numbers.update({r["seat_id"]: (r["number"], time.monotonic()) for r in new})
                _seen = last


def known(seat: int) -> tuple[int, float] | None:
    """The same as `newest`, without asking the database."""
    return _numbers.get(seat)


def newest(seat: int) -> tuple[int, float]:
    """The number, and when this process saw it. Zero for a seat that does not exist."""
    if found := known(seat):
        return found
    watched = _seen is not None
    with tx() as c:
        row = c.execute(NEWEST, {"seat": seat}).fetchone()
    assert row
    read = (int(row["number"]), 0.0)
    with _lock:  # something newer may have come meanwhile
        return _numbers.setdefault(seat, read) if watched and row["known"] else read
