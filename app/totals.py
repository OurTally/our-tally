"""Adding up the votes of the counted station forms, for a seat or a part of it."""
from typing import Any

from app.db import Conn, Row
from app.shown import BALLOTS, FIGURES, OPEN_SEAT, SLOTS, UNDER, everywhere, read_all, with_turnout

STATIONS = f"""WITH {SLOTS}, {BALLOTS}, n AS (SELECT seat_id, count(*) FILTER (WHERE over_register AND NOT counted) AS held,
      count(*) FILTER (WHERE counted AND votes_status = 'under_review') AS under_review, {FIGURES}
    FROM slot LEFT JOIN ballots USING (version_id) GROUP BY seat_id)
  SELECT s.id, s.office, a.id AS area_id, a.code, a.name, n.* FROM seats s JOIN areas a ON a.id = s.area_id
  LEFT JOIN n ON n.seat_id = s.id
  WHERE s.election_id = %(e)s AND {OPEN_SEAT} AND (%(seat)s::bigint IS NULL OR s.id = %(seat)s) ORDER BY s.id"""
SUMS = f"""WITH {SLOTS}
  SELECT slot.seat_id, r.field, sum(r.value) AS total, sum(r.value) FILTER (WHERE r.settled_by = 'ai') AS ai_agreed,
    sum(r.value) FILTER (WHERE r.settled_by <> 'ai') AS people_confirmed,
    count(*) FILTER (WHERE r.mark <> 'written') AS stations_without_a_number
  FROM slot JOIN field_results r ON r.version_id = slot.version_id WHERE slot.counted GROUP BY 1, 2"""


def totals(c: Conn, election_id: str, seat: int | None = None, area: int | None = None) -> list[Row]:
    """Totals for each seat, from the current station forms only. A total nobody has written a number for is null."""
    args = {"e": election_id, "seat": seat, "area": area, "office": None, "figures": True}
    read_all(c, everywhere(c, seat, area))
    sums: dict[int, dict[str, Row]] = {}
    for r in c.execute(SUMS, args):
        sums.setdefault(r["seat_id"], {})[r["field"]] = r
    done = {s["id"]: _seat_totals(s) for s in c.execute(STATIONS, args)}
    for k in c.execute(f"""SELECT k.* FROM candidates k JOIN seats s ON s.id = k.seat_id WHERE s.election_id = %(e)s AND {OPEN_SEAT}
                          AND (%(seat)s::bigint IS NULL OR s.id = %(seat)s) ORDER BY k.ballot_order""", args):
        field = f"candidate_{k['ballot_order']}"
        votes = sums.get(k["seat_id"], {}).get(field, {})
        done[k["seat_id"]]["candidates"].append({
            "candidate": field, "name": k["name"], "party": k["party"], "ai_agreed": votes.get("ai_agreed"),
            "people_confirmed": votes.get("people_confirmed"),
            "stations_without_a_number": votes.get("stations_without_a_number", 0)})
    read_all(c, False)
    return list(done.values())


def _seat_totals(s: Row) -> Row:
    """`held` is a part of `waiting`, and `under_review` a part of `tallied`."""
    return {
        "seat": {"id": s["id"], "office": s["office"], "area": {"id": s["area_id"], "code": s["code"], "name": s["name"]}},
        "candidates": [], **with_turnout(s), "held": s["held"] or 0, "under_review": s["under_review"] or 0}


# The last change to what is counted or checked, over every file the station forms ever had. Quiet spot checks do not
# count: nothing changes in public until they are answered.
CHANGES = """('form_received', 'form_replaced', 'form_not_usable', 'form_usable_again', 'settled', 'corrected', 'read_again', 'form_retallied', 'files_swapped',
  'register_changed')"""
CHANGED = f"""SELECT greatest(
    (SELECT max(at) FROM audit_log WHERE detail->>'version_id' {{of_these}} AND action IN {CHANGES}),
    (SELECT max(created_at) FROM tasks WHERE version_id {{of_these}}
      AND kind <> 'detail' AND reason NOT IN ('known', 'audit'))) AS at"""
FILES = """SELECT v.id FROM forms f JOIN form_versions v ON v.form_id = f.id
    WHERE f.seat_id = %(seat)s AND f.station_id IS NOT NULL"""


def last_change(c: Conn, seat: int, area: int | None) -> Any:
    args: Row = {"seat": seat}
    if everywhere(c, seat, area):
        of_these = f"IN ({FILES})"
    else:  # One step at a time, so that Postgres knows how few rows there are and uses its indexes.
        of_these = "= ANY(%(ids)s)"
        inside = "" if area is None else " AND f.station_id = ANY(%(inside)s)"
        args["inside"] = [r["id"] for r in c.execute(
            f"{UNDER} SELECT st.id FROM under JOIN stations st ON st.ward_id = under.id", {"area": area})]
        args["ids"] = [r["id"] for r in c.execute(FILES + inside, args)]
    row = c.execute(CHANGED.format(of_these=of_these), args).fetchone()
    return row["at"] if row else None
