"""What anyone can read without an account: elections, areas, seats and results."""
import time
from collections.abc import Callable
from threading import Lock
from typing import Annotated, Any

from fastapi import APIRouter, Query

from app import live
from app.config import settings
from app.db import Conn, Row
from app.errors import Problem
from app.parties import party
from app.routes.reads import Cursor, Id, Limit, Office, public_reads
from app.shown import (
    BALLOTS,
    FIGURES,
    NO_TURNOUT,
    OPEN_SEAT,
    SLOTS,
    election_exists,
    everywhere,
    missing,
    number,
    one,
    page,
    read_all,
    seat_exists,
    snapshot,
    with_turnout,
)
from app.totals import last_change, totals

router = APIRouter()
reads = public_reads()
KEEP = 30  # seconds, at most
# The number of the newest results a page has heard of. It changes nothing in the reply: a copy that a browser or CDN made
# for an earlier number is just not used again.
Version = Annotated[int, Query(ge=0, lt=2**53)]
NOTHING: Row = dict.fromkeys(("forms_total", "tallied", "confirmed", "missing", "over_register", *NO_TURNOUT))
_kept: dict[Any, tuple[float, Row, float]] = {}  # (until when, the answer, when we began to add it up)
_adding_up = Lock()


def keep(key: Any, make: Callable[[], Row]) -> Row:
    """Adding up the whole country takes seconds, so an answer is given again for a while, and only one is worked out at
    a time. Meanwhile others get the previous answer, or wait for the first one."""
    until, answer, _ = _kept.get(key, (0.0, {}, 0.0))
    if time.monotonic() < until:
        return answer
    if not _adding_up.acquire(timeout=0 if answer else 10):
        if answer:
            return answer
        raise Problem(503, "busy", "Many people are reading the results now. Try again soon.", {"Retry-After": "5"})
    try:
        until, answer, _ = _kept.get(key, (0.0, {}, 0.0))
        if time.monotonic() >= until:  # nobody did it while we waited
            began = time.monotonic()
            answer = make()
            # What is quick to add up is fresh within seconds. Only the whole country is kept for long.
            keep_for = min(KEEP, max(2, 10 * (time.monotonic() - began)))
            if len(_kept) >= 1000:
                _kept.clear()
            _kept[key] = (time.monotonic() + keep_for, answer, began)
        return answer
    finally:
        _adding_up.release()


def still_old(election: str, seat: int, office: str, since: float) -> bool:
    """Would someone who asks now for the results of this seat, or its areas, still get an answer from before `since`?"""
    now = time.monotonic()
    return any(until > now and began <= since and (key[:2] == (election, seat) or (key[0] in ("areas", "leaders") and key[1] == election and key[3] in (None, office)))
               for key, (until, _, began) in list(_kept.items()))


@reads.get("/config")
def config() -> Row:
    """The settings of the server that a browser needs. Name each one here: the others hold secrets.
    `turnstile_site_key` is for the bot check before POST /helpers, null when there is none."""
    return {"poll_seconds": settings.poll_seconds, "turnstile_site_key": settings.turnstile_site_key or None}


# Browsing -----------------------------------------------------------------------------------------------------


@reads.get("/elections")
def elections(cursor: Cursor = "", limit: Limit = 100) -> Row:
    with snapshot() as c:
        rows = c.execute(
            f"""SELECT id, name, held_on, status, slug, ARRAY(SELECT DISTINCT station_form_type FROM seats s
                 WHERE election_id = e.id AND {OPEN_SEAT} ORDER BY 1) AS form_types
               FROM elections e WHERE status <> 'draft' AND id > %s ORDER BY id LIMIT %s""", (cursor, limit + 1)).fetchall()
    return page(rows, limit, "id")


@reads.get("/elections/{election_id}/areas")
def areas(
    election_id: str, parent: Id | None = None, office: Office | None = None, cursor: Cursor = "", limit: Limit = 2000, v: Version = 0,
) -> Row:
    """The areas directly inside `parent`; without it, the counties. The counts of forms are for
    one office, or for all without `office`. Turnout and voters are for one office, so without it they are null."""
    return keep(("areas", election_id, parent, office, cursor, limit),
                lambda: _areas(election_id, parent, office, cursor, limit))


def _areas(election_id: str, parent: int | None, office: str | None, cursor: str, limit: int) -> Row:
    with snapshot() as c:
        election_exists(c, election_id)
        above = one(c, "area", """SELECT id, kind::text FROM areas WHERE election_id = %(e)s
                                  AND CASE WHEN %(p)s::bigint IS NULL THEN kind = 'country' ELSE id = %(p)s END""",
                    {"e": election_id, "p": parent})
        read_all(c, above["kind"] == "country")
        rows = c.execute(
            f"""WITH {SLOTS}, {BALLOTS}, n AS (SELECT slot.inside[%(level)s] AS area_id, count(DISTINCT station_id) AS stations,
                    {FIGURES}
                  FROM slot LEFT JOIN ballots USING (version_id) GROUP BY 1)
                SELECT a.id, a.kind, a.code, a.name, a.slug, a.parent_id, coalesce(n.stations, 0) AS stations,
                  to_jsonb(n) AS figures
                FROM areas a LEFT JOIN n ON n.area_id = a.id WHERE a.parent_id = %(area)s AND a.code > %(cursor)s
                ORDER BY a.code LIMIT %(n)s""",
            {"e": election_id, "seat": None, "area": above["id"], "office": office, "cursor": cursor, "n": limit + 1,
             # `level` is the place in `inside`.
             "figures": office is not None, "level": {"country": 3, "county": 2, "constituency": 1}.get(above["kind"], 1)}).fetchall()
    for r in rows:
        found = r.pop("figures")
        r.update(with_turnout(found or NOTHING) | (NO_TURNOUT if office is None else {}))
    return page(rows, limit, "code")


@reads.get("/elections/{election_id}/seats")
def seats(election_id: str, office: Office | None = None, area: Id | None = None, cursor: Cursor = "0",
          limit: Limit = 2000) -> Row:
    """With `area`, only the seats that everyone there votes for: its own and those of the areas around it. `offices` names every office with an open seat, and `not_open` counts the seats of each office that are not open yet, which are not in the list. The candidates come with one seat, or with its results."""
    with snapshot() as c:
        election_exists(c, election_id)
        offices = c.execute(f"""SELECT s.office, bool_or({OPEN_SEAT}) AS open, count(*) FILTER (WHERE NOT {OPEN_SEAT}) AS not_open
                                FROM seats s WHERE s.election_id = %s GROUP BY 1 ORDER BY 1""", (election_id,)).fetchall()
        rows = c.execute(
            f"""WITH RECURSIVE up AS (SELECT id, parent_id FROM areas WHERE id = %(area)s
                  UNION ALL SELECT a.id, a.parent_id FROM areas a JOIN up ON a.id = up.parent_id)
                {SEAT} WHERE s.election_id = %(e)s AND {OPEN_SEAT} AND (%(office)s::office IS NULL OR s.office = %(office)s::office)
                  AND (%(area)s::bigint IS NULL OR s.area_id IN (SELECT id FROM up)) AND s.id > %(cursor)s
                ORDER BY s.id LIMIT %(n)s""",
            {"e": election_id, "office": office, "area": area, "cursor": number(cursor), "n": limit + 1}).fetchall()
    return {"offices": [r["office"] for r in offices if r["open"]],
            "not_open": {r["office"]: r["not_open"] for r in offices if r["not_open"]}, **page(rows, limit, "id")}


SEAT = """SELECT s.id, s.office, s.station_form_type AS form_type,
    jsonb_build_object('id', a.id, 'kind', a.kind, 'code', a.code, 'name', a.name) AS area
  FROM seats s JOIN areas a ON a.id = s.area_id"""


@reads.get("/elections/{election_id}/seats/{seat_id}")
def seat(election_id: str, seat_id: int) -> Row:
    if not 0 <= seat_id < 2**63:
        raise missing("seat")
    with snapshot() as c:
        election_exists(c, election_id)
        seat_exists(c, election_id, seat_id)
        row = one(c, "seat", f"{SEAT} WHERE s.election_id = %s AND s.id = %s", (election_id, seat_id))
        names = c.execute("""SELECT 'candidate_' || ballot_order AS candidate, ballot_order, name, party FROM candidates
                             WHERE seat_id = %s ORDER BY ballot_order""", (seat_id,)).fetchall()
    return {**row, "candidates": names}


# Results -------------------------------------------------------------------------------------------------------


@reads.get("/results")
def results(election: str, seat: Id, area: Id | None = None, v: Version = 0) -> Row:
    """`number` grows with every change of the seat, see /results/stream."""
    return keep((election, seat, area), lambda: _results(election, seat, area))


def _results(election: str, seat: int, area: int | None) -> Row:
    with snapshot() as c:
        return results_in(c, election, seat, area)


def results_in(c: Conn, election: str, seat: int, area: int | None) -> Row:
    """The results as they are in this snapshot, for a reply that needs them beside other numbers."""
    known = live.newest(seat)[0]  # before the numbers are read, so it never promises more than they hold
    election_exists(c, election)
    seat_exists(c, election, seat)
    if area is not None:
        one(c, "area", "SELECT 1 FROM areas WHERE id = %s AND election_id = %s", (area, election))
    read_all(c, everywhere(c, seat, area))
    found = totals(c, election, seat, area)[0]
    held_on = one(c, "election", "SELECT held_on FROM elections WHERE id = %s", (election,))["held_on"]
    for k in found["candidates"]:
        p = party(k["party"], held_on)
        k.update(party_colour=p["colour"], party_symbol=p["symbol"])
    return {"election": election, "area": area, "official": False, "number": known, **found,
            "updated_at": last_change(c, seat, area)}


router.include_router(reads)
