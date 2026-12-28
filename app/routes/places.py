"""Polling stations, and the centres they are in, found by name."""
import re
from typing import Annotated

from fastapi import APIRouter, Query

from app import addresses
from app.db import Row
from app.place_search import centres, search
from app.routes.reads import Cursor, Id, Limit, Office, public_reads
from app.shown import (
    CONFIRMED,
    COUNTED,
    NO_TURNOUT,
    OPEN_SEAT,
    STATE,
    STATES,
    STATION,
    STREAMS,
    UNDER,
    ballots_of,
    election_exists,
    figures,
    missing,
    number,
    one,
    page,
    snapshot,
    with_turnout,
)

router = APIRouter()
reads = public_reads()


def escaped(q: str) -> str:
    """What someone typed, to look for exactly that with LIKE."""
    return re.sub(r"([\\%_])", r"\\\1", q.replace("\0", "").strip())


@reads.get("/stations")
def stations(
    election: str | None = None, area: Id | None = None, office: Office | None = None,
    q: Annotated[str, Query(max_length=100)] = "", cursor: Cursor = "0", limit: Limit = 50,
) -> Row:
    """Every station with its counts of forms, for one office or for all. `state` is that of the form that is least far;
    null when no seat fits. Turnout is for one office, so without `office` it is null."""
    with snapshot() as c:
        rows = c.execute(
            f"""{UNDER}, found AS (SELECT {STATION}, st.ward_id FROM stations st
                WHERE st.id > %(cursor)s AND st.election_id = ANY(ARRAY(SELECT id FROM elections WHERE status <> 'draft'))
                  AND (%(e)s::text IS NULL OR st.election_id = %(e)s)
                  AND (%(area)s::bigint IS NULL OR st.ward_id IN (SELECT id FROM under))
                  AND (st.centre_name ILIKE '%%' || %(like)s || '%%' OR st.code LIKE %(like)s || '%%')
                ORDER BY st.id LIMIT %(n)s)
                SELECT found.*, n.* FROM found JOIN areas w ON w.id = found.ward_id JOIN areas co ON co.id = w.parent_id
                JOIN areas cy ON cy.id = co.parent_id CROSS JOIN LATERAL (
                  SELECT min(version_id) AS version_id, count(*) AS forms_total,
                    count(*) FILTER (WHERE counted) AS tallied, count(*) FILTER (WHERE state = 'confirmed') AS confirmed,
                    count(*) FILTER (WHERE state = 'missing') AS missing, count(*) FILTER (WHERE counted AND over) AS over_register,
                    (%(states)s::text[])[min(array_position(%(states)s::text[], state))] AS state FROM (
                  SELECT {STATE} AS state, v.id AS version_id, {COUNTED} AS counted, 'over_register' = ANY(v.flags) AS over
                  FROM seats s LEFT JOIN forms f ON f.seat_id = s.id AND f.station_id = found.id
                  LEFT JOIN form_versions v ON v.id = f.current_version_id
                  WHERE {OPEN_SEAT} AND s.area_id IN (w.id, co.id, cy.id, cy.parent_id)
                    AND (%(office)s::office IS NULL OR s.office = %(office)s::office)) x) n ORDER BY found.id""",
            {"e": election, "area": area, "office": office, "like": escaped(q), "cursor": number(cursor),
             "n": limit + 1, "states": list(STATES)}).fetchall()
        for r in rows:
            r["counted"] = r["tallied"] > 0
        ballots = ballots_of(c, rows) if office else {}
    for r in rows:
        voters = {"registered_voters": r["registered_voters"]}
        r.update(figures([r], ballots) if office else with_turnout(r | NO_TURNOUT) | NO_TURNOUT | voters)
        for k in ("ward_id", "version_id", "counted"):
            del r[k]
    return page(rows, limit, "id")


@reads.get("/places")
def places(
    election: str, q: Annotated[str, Query(max_length=100)] = "", area: Id | None = None,
    office: Office | None = None, cursor: Annotated[str, Query(pattern=r"^([0-9]{13})?$")] = "",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> Row:
    """Polling centres by name, each with all its streams. `q` is words from the name of the centre or of the areas it
    is in, in any order, or the start of a station code. Centres whose name begins with it come first. Everything about forms is for one office:
    without `office`, the first one of the election."""
    with snapshot() as c:
        c.execute("SET LOCAL jit = off")  # compiling takes longer than the query, which runs while people type
        election_exists(c, election)
        first = c.execute(f"SELECT min(office)::text AS office FROM seats s WHERE election_id = %s AND {OPEN_SEAT}", (election,)).fetchone()
        office = office or (first["office"] if first else None)
        found = search(centres(c, election), q, area, None if cursor else limit + 1)
        begin = next((n for n, x in enumerate(found, 1) if x.code == cursor), len(found)) if cursor else 0
        shown = found[begin:begin + limit]
        # The wards find the stations by index; the codes then keep only these centres.
        rows = c.execute(
            f"""SELECT left(st.code, 13) AS centre, st.id, st.stream, st.registered_voters, w.name AS ward,
                  co.name AS constituency, cy.name AS county, f.id AS form_id, e.slug AS election_slug,
                  ARRAY[cy.slug, co.slug, w.slug, st.slug] AS slugs, v.id AS version_id, {COUNTED} AS counted,
                  coalesce('over_register' = ANY(v.flags), false) AS over_register,
                  CASE WHEN s.id IS NOT NULL THEN {STATE} END AS state
                FROM stations st JOIN areas w ON w.id = st.ward_id JOIN areas co ON co.id = w.parent_id
                JOIN areas cy ON cy.id = co.parent_id JOIN elections e ON e.id = st.election_id
                LEFT JOIN seats s ON s.election_id = %(e)s AND {OPEN_SEAT} AND s.office = %(office)s::office
                  AND s.area_id IN (w.id, co.id, cy.id, cy.parent_id)
                LEFT JOIN forms f ON f.seat_id = s.id AND f.station_id = st.id
                LEFT JOIN form_versions v ON v.id = f.current_version_id
                WHERE st.ward_id = ANY(%(wards)s) AND left(st.code, 13) = ANY(%(centres)s) ORDER BY st.stream""",
            {"e": election, "office": office, "wards": list({x.ward_id for x in shown}),
             "centres": [x.code for x in shown]}).fetchall()
        ballots = ballots_of(c, rows)
    streams: dict[str, list[Row]] = {}
    for r in rows:
        streams.setdefault(r["centre"], []).append(r)
    items = [
        {"name": x.name, **{k: ours[0][k] for k in ("ward", "constituency", "county")}, **figures(ours, ballots),
         "stations": [{**{k: r[k] for k in ("id", "stream", "form_id")},
                       "address": addresses.stream(r["election_slug"], office or "", r["slugs"], r["stream"], len(ours)), "state": r["state"], **figures([r], ballots)}
                      for r in ours]}
        for x in shown for ours in [streams[x.code]]]
    return {"office": office, "items": items, "next_cursor": shown[-1].code if len(found) > begin + limit else None}


@reads.get("/stations/{station_id}")
def station(station_id: int) -> Row:
    """One station and every form it should have. A form we do not have yet has no id."""
    if not 0 <= station_id < 2**63:
        raise missing("station")
    with snapshot() as c:
        row = one(c, "station", f"""SELECT {STATION}, {STREAMS}, ARRAY[w.id, co.id, cy.id, cy.parent_id] AS inside, e.slug AS election_slug,
              ARRAY[cy.slug, co.slug, w.slug, st.slug] AS slugs,
              jsonb_build_object('id', w.id, 'code', w.code, 'name', w.name) AS ward,
              jsonb_build_object('id', co.id, 'code', co.code, 'name', co.name) AS constituency,
              jsonb_build_object('id', cy.id, 'code', cy.code, 'name', cy.name) AS county
            FROM stations st JOIN areas w ON w.id = st.ward_id JOIN areas co ON co.id = w.parent_id
            JOIN areas cy ON cy.id = co.parent_id JOIN elections e ON e.id = st.election_id AND e.status <> 'draft'
            WHERE st.id = %s""", (station_id,))
        row["forms"] = c.execute(
            f"""SELECT f.id, s.id AS seat_id, s.office AS seat, coalesce(f.form_type, s.station_form_type) AS form_type,
                  CASE WHEN v.id IS NOT NULL THEN v.votes_status::text WHEN f.id IS NOT NULL THEN 'not_usable' END
                    AS votes_status, {COUNTED} AS tallied, coalesce({CONFIRMED}, false) AS confirmed
                FROM seats s LEFT JOIN forms f ON f.seat_id = s.id AND f.station_id = %s
                LEFT JOIN form_versions v ON v.id = f.current_version_id
                WHERE {OPEN_SEAT} AND s.area_id = ANY(%s) ORDER BY s.office""", (station_id, row.pop("inside"))).fetchall()
    election, slugs = row.pop("election_slug"), row.pop("slugs")
    for f in row["forms"]:
        f["address"] = addresses.stream(election, f["seat"], slugs, row["stream"], row["streams"])
    return row


router.include_router(reads)
