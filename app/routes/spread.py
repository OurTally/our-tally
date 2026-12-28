"""How the votes for one seat are spread: for every candidate, in each area or polling station inside one area."""
from collections import Counter
from typing import Any

from fastapi import APIRouter

from app import addresses
from app.db import Conn, Row
from app.routes.public import Version, keep, results_in
from app.routes.reads import Id, public_reads
from app.shown import SLOTS, everywhere, one, read_all, snapshot

router = APIRouter()
reads = public_reads()
INSIDE = {"country": 3, "county": 2, "constituency": 1}  # places in `inside`, as SLOTS gives them
COUNTS = """count(*) AS forms_total, count(*) FILTER (WHERE slot.counted) AS tallied,
    count(*) FILTER (WHERE slot.version_id IS NULL) AS missing"""
AREAS = f"""WITH {SLOTS}, n AS (SELECT {{part}} AS id, {COUNTS} FROM slot GROUP BY 1)
    SELECT a.id, a.kind, a.name, a.slug, n.forms_total, n.tallied, n.missing FROM n JOIN areas a USING (id) ORDER BY a.code"""
# `place` numbers the schools: a school keeps its streams together, also when two schools have the same name.
POLLING_STATIONS = f"""WITH {SLOTS}, n AS (SELECT slot.station_id AS id, min(slot.form_id) AS form_id, {COUNTS} FROM slot GROUP BY 1)
    SELECT st.id, st.centre_name AS name, st.stream, dense_rank() OVER (ORDER BY st.centre_name, left(st.code, 13)) AS place,
      n.form_id, n.forms_total, n.tallied, n.missing,
      e.slug AS election_slug, ARRAY[cy.slug, co.slug, w.slug, st.slug] AS slugs
    FROM n JOIN stations st USING (id) JOIN elections e ON e.id = st.election_id JOIN areas w ON w.id = st.ward_id
    JOIN areas co ON co.id = w.parent_id JOIN areas cy ON cy.id = co.parent_id ORDER BY place, st.stream"""


@reads.get("/results/spread")
def spread(election: str, seat: Id, area: Id | None = None, v: Version = 0) -> Row:
    """The votes of every candidate in each area directly inside `area`; in a ward, at each polling station. Without
    `area`, inside the area that votes for the seat. `result` is the reply of
    `/results` at the same moment: the same forms count, so the rows add up to it.
    A form that is not in the tally has no votes here: null, not 0."""
    return keep((election, seat, area, "spread"), lambda: _spread(election, seat, area))


def _spread(election: str, seat: int, area: int | None) -> Row:
    with snapshot() as c:
        whole = results_in(c, election, seat, area)
        found = one(c, "seat", "SELECT area_id, office FROM seats WHERE id = %s", (seat,))
        here = one(c, "area", "SELECT id, kind::text FROM areas WHERE id = %s AND election_id = %s",
                   (found["area_id"] if area is None else area, election))
        read_all(c, everywhere(c, seat, None if here["kind"] == "country" else area))
        level = INSIDE.get(here["kind"])
        part = f"slot.inside[{level}]" if level else "slot.station_id"
        args: Row = {"e": election, "seat": seat, "area": here["id"], "office": None}
        votes = part_votes(c, part, args)
        rows = c.execute(AREAS.format(part=part) if level else POLLING_STATIONS, args).fetchall()
    if not level:
        streams = Counter(r["place"] for r in rows)
        for r in rows:
            r["address"] = addresses.stream(r.pop("election_slug"), found["office"], r.pop("slugs"), r["stream"], streams[r["place"]])
    return {"result": whole, "inside": "areas" if level else "stations",
            "items": [{**r, "waiting": r["forms_total"] - r["tallied"] - r["missing"], "votes": votes.get(r["id"])} for r in rows]}


def part_votes(c: Conn, part: str, args: Row) -> dict[int, dict[str, Any]]:
    """For each part, the votes of each candidate on the forms in the tally. Null when nobody wrote a number for them."""
    found: dict[int, dict[str, Any]] = {}
    for r in c.execute(
        f"""WITH {SLOTS} SELECT {part} AS id, r.field, sum(r.value)::bigint AS votes
            FROM slot JOIN field_results r ON r.version_id = slot.version_id
            WHERE slot.counted AND starts_with(r.field, 'candidate_') GROUP BY 1, 2""", args):
        found.setdefault(r["id"], {})[r["field"]] = r["votes"]
    return found


router.include_router(reads)
