"""What may be shown of a form, and how far it is. Every public reply and stored set uses these rules, so that a number
that is still being checked is never sent, in any reply, history, download or log."""
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.db import Conn, Row, tx
from app.errors import Problem

BEING_CHECKED: Row = {"mark": "being_checked"}
COUNTS = ("registered", "rejected", "objected", "disputed", "valid")
FIELD = re.compile(r"candidate_\d+|detail_\w+|serial_number|station|total|" + "|".join(COUNTS))

# app/settle.py gives these three statuses only when every number on the form is settled. A form still waiting for
# people can have some settled numbers, but none of it is added up. More votes than registered voters are held until a
# reviewer has approved exactly those numbers. Needs `f` (forms) and `v` (form_versions).
COUNTED = """coalesce(v.votes_status IN ('ai_agreed', 'people_confirmed', 'under_review') AND f.station_id IS NOT NULL
  AND f.current_version_id = v.id AND (NOT 'over_register' = ANY(v.flags) OR v.over_approved IS NOT NULL), false)"""
# The numbers that add up to each other: with all but one of them, anyone can work out the last. The other counts are in
# no sum (see app/checks.py). Needs `r` (field_results).
VOTES = "(starts_with(r.field, 'candidate_') OR r.field IN ('total', 'valid'))"
# True while any of them is being checked on a form that is not counted: then all of them are hidden. A counted form
# that was marked as wrong keeps showing the numbers that are counted.
HIDDEN = f"""(NOT {COUNTED} AND (
    (SELECT count(*) FROM field_results r WHERE r.version_id = v.id AND {VOTES})
      < 2 + (SELECT count(*) FROM candidates WHERE seat_id = f.seat_id)
    OR EXISTS (SELECT 1 FROM tasks r WHERE r.version_id = v.id AND r.state IN ('open', 'reviewer') AND r.reason <> 'known'
      AND (r.kind = 'whole_form' OR {VOTES}))))"""
# On a form that is not counted, any other number is hidden too while someone is being asked about it. Needs `r`
# (field_results) and the columns `votes_hidden` and `counted`.
FIELD_HIDDEN = f"""((votes_hidden AND {VOTES}) OR (NOT counted AND EXISTS (SELECT 1 FROM tasks t
    WHERE t.version_id = r.version_id AND t.state IN ('open', 'reviewer') AND t.reason <> 'known'
      AND (t.kind = 'whole_form' OR t.field = r.field))))"""
# Two flags name one box and say what is in it, so they wait until every number of the form can be shown. The others stay,
# because people must see why a form is not in the tally. A form that adds up other forms always keeps its flags.
FLAGS = f"""CASE WHEN f.station_id IS NOT NULL AND NOT {COUNTED} AND (
      (SELECT count(*) FROM field_results r WHERE r.version_id = v.id
         AND ({VOTES} OR r.field IN ('registered', 'rejected', 'objected', 'disputed')))
        < 6 + (SELECT count(*) FROM candidates WHERE seat_id = f.seat_id)
      OR EXISTS (SELECT 1 FROM tasks t WHERE t.version_id = v.id AND t.state IN ('open', 'reviewer')
        AND t.reason <> 'known' AND t.kind IN ('number', 'whole_form')))
    THEN array(SELECT x FROM unnest(v.flags) x WHERE x NOT IN ('total_left_blank', 'differs_from_register'))
    ELSE v.flags END"""
# How far a form is. "Tallied" means that its votes are in the tally, whether AI or people read it. "Confirmed" is a part
# of that: people or a reviewer confirmed every vote number, also the rejected votes. "Waiting" is everything else that
# arrived: not read yet, not settled by AI, or held.
CONFIRMED = f"""(v.votes_status = 'people_confirmed' AND {COUNTED} AND NOT EXISTS (SELECT 1 FROM field_results r
  WHERE r.version_id = v.id AND r.settled_by = 'ai' AND ({VOTES} OR r.field = 'rejected')))"""
STATES = ("missing", "waiting", "tallied", "confirmed")  # the least far first
STATE = f"""CASE WHEN v.id IS NULL THEN 'missing' WHEN {CONFIRMED} THEN 'confirmed' WHEN {COUNTED} THEN 'tallied'
    ELSE 'waiting' END"""
# What everyone may see: an admin has confirmed the seat's ballot order. No seat of a draft is open. Needs `s` (seats).
OPEN_SEAT = "s.opened_at IS NOT NULL"
# One row for every form each station should have, whether or not it has arrived. Seats that are not open have none.
SLOTS = f"""place AS (
    SELECT st.id, st.registered_voters, ARRAY[w.id, co.id, cy.id, cy.parent_id] AS inside FROM stations st
    JOIN areas w ON w.id = st.ward_id JOIN areas co ON co.id = w.parent_id JOIN areas cy ON cy.id = co.parent_id
    WHERE st.election_id = %(e)s
      AND (%(area)s::bigint IS NULL OR %(area)s IN (w.id, co.id, cy.id, cy.parent_id))),
  slot AS (
    SELECT s.id AS seat_id, p.id AS station_id, p.registered_voters, f.id AS form_id, v.id AS version_id,
      v.votes_status, {COUNTED} AS counted, 'over_register' = ANY(v.flags) AS over_register,
      {HIDDEN} AS votes_hidden, {STATE} AS state, p.inside
    FROM place p CROSS JOIN LATERAL unnest(p.inside) a (id) JOIN seats s ON s.area_id = a.id AND {OPEN_SEAT}
    LEFT JOIN forms f ON f.seat_id = s.id AND f.station_id = p.id
    LEFT JOIN form_versions v ON v.id = f.current_version_id
    WHERE (%(seat)s::bigint IS NULL OR s.id = %(seat)s) AND (%(office)s::office IS NULL OR s.office = %(office)s::office))"""
# Votes cast (for candidates, plus rejected) on each counted form that has every one of those numbers. Follows `SLOTS`.
# Numbers that are hidden belong to forms that are not counted, so they are never in here.
BALLOTS = """ballots AS (SELECT r.version_id, sum(r.value) AS cast_votes FROM slot JOIN field_results r USING (version_id)
    WHERE slot.counted AND %(figures)s AND (starts_with(r.field, 'candidate_') OR r.field = 'rejected')
    GROUP BY 1 HAVING bool_and(r.mark = 'written') AND bool_or(r.field = 'rejected'))"""
# Turnout so far: the votes cast on those forms, and the registered voters of the same forms. Never the voters of
# stations still to come, which would make turnout look low.
FIGURES = """count(*) AS forms_total, count(*) FILTER (WHERE slot.counted) AS tallied,
    count(*) FILTER (WHERE slot.state = 'confirmed') AS confirmed,
    count(*) FILTER (WHERE slot.version_id IS NULL) AS missing,
    count(*) FILTER (WHERE slot.counted AND slot.over_register) AS over_register,
    sum(slot.registered_voters) AS registered_voters,
    count(cast_votes) FILTER (WHERE slot.registered_voters > 0) AS turnout_forms,
    sum(cast_votes) FILTER (WHERE slot.registered_voters > 0) AS voted,
    sum(slot.registered_voters) FILTER (WHERE cast_votes IS NOT NULL AND slot.registered_voters > 0)
      AS turnout_registered_voters"""
STATION = "st.id, st.code, st.centre_name AS name, st.stream, st.registered_voters, st.election_id"
# The first 13 digits of a code name the polling centre; the last two are the stream.
STREAMS = """(SELECT count(*) FROM stations x WHERE x.election_id = st.election_id
  AND x.code BETWEEN left(st.code, 13) || '00' AND left(st.code, 13) || '99') AS streams"""
# The form of a seat that is not open is for admins only. Needs `f` (forms).
PUBLIC_FORM = f"EXISTS (SELECT 1 FROM seats s WHERE s.id = f.seat_id AND {OPEN_SEAT})"
UNDER = """WITH RECURSIVE under AS (SELECT id FROM areas WHERE id = %(area)s
             UNION ALL SELECT a.id FROM areas a JOIN under ON a.parent_id = under.id)"""


@contextmanager
def snapshot() -> Iterator[Conn]:
    """Read everything as it was at one moment, so totals and their parts always agree."""
    with tx() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        yield c


def read_all(c: Conn, whole: bool) -> None:
    """Postgres expects few rows from `SLOTS`. For the whole country that guess makes it look up each number on its own,
    which takes four times as long as reading them all. For less, compiling the query takes longer than running it."""
    c.execute(f"SET LOCAL enable_nestloop = {'off' if whole else 'on'}")
    c.execute(f"SET LOCAL jit = {'on' if whole else 'off'}")
    c.execute(f"SET LOCAL enable_sort = {'off' if whole else 'on'}")


def everywhere(c: Conn, seat: int | None, area: int | None) -> bool:
    return area is None and (seat is None or c.execute(
        "SELECT 1 FROM seats WHERE id = %s AND area_kind = 'country'", (seat,)).fetchone() is not None)


def missing(what: str) -> Problem:
    return Problem(404, "not_found", f"There is no such {what}.")


def one(c: Conn, what: str, sql: str, args: Any) -> Row:
    row = c.execute(sql, args).fetchone()
    if not row:
        raise missing(what)
    return row


def election_exists(c: Conn, election_id: str) -> None:
    """A draft is for admins only: in public it does not exist."""
    one(c, "election", "SELECT 1 FROM elections WHERE id = %s AND status <> 'draft'", (election_id,))


def seat_exists(c: Conn, election_id: str, seat_id: int) -> None:
    seat = one(c, "seat", f"SELECT {OPEN_SEAT} AS open FROM seats s WHERE s.id = %s AND s.election_id = %s", (seat_id, election_id))
    if not seat["open"]:
        raise Problem(404, "not_open_yet", "This seat is not open yet.")


def number(text: str) -> int:
    if not re.fullmatch(r"[0-9]{1,18}", text):
        raise Problem(400, "bad_cursor", "The cursor is not valid.")
    return int(text)


def page(rows: list[Row], size: int, key: str, name: str = "items") -> Row:
    """`rows` was read with one row more than `size`, to know whether there is a next page."""
    more = len(rows) > size
    return {name: rows[:size], "next_cursor": str(rows[size - 1][key]) if more else None}


def with_turnout(n: Row) -> Row:
    """The figures of one stream, centre, area or seat for one office, from `FIGURES` or `figures`. Turnout is a share
    (0.531), null when no form can be used, and above 1 when the numbers say so."""
    counts = {k: n[k] or 0 for k in ("forms_total", "tallied", "confirmed", "missing", "over_register", "turnout_forms")}
    everyone, voted, voters = (None if n[k] is None else int(n[k])
                               for k in ("registered_voters", "voted", "turnout_registered_voters"))
    return {**counts, "waiting": counts["forms_total"] - counts["tallied"] - counts["missing"],
            "registered_voters": everyone, "voted": voted, "turnout_registered_voters": voters,
            "turnout": round(voted / voters, 4) if voters and voted is not None else None}


# Voters cannot be added up over several offices, so these need one office.
NO_TURNOUT: Row = dict.fromkeys(("registered_voters", "voted", "turnout_registered_voters", "turnout_forms", "turnout"))


def figures(streams: list[Row], ballots: dict[str, int]) -> Row:
    """The same figures as `FIGURES`, for a few streams that were read already. A stream without a seat has no form."""
    ours = [r for r in streams if r["state"]]
    used = [r for r in ours if r["version_id"] in ballots and r["registered_voters"] > 0]
    return with_turnout({
        "forms_total": len(ours), "tallied": sum(r["counted"] for r in ours),
        "confirmed": sum(r["state"] == "confirmed" for r in ours),
        "missing": sum(r["version_id"] is None for r in ours),
        "over_register": sum(r["counted"] and r["over_register"] for r in ours), "turnout_forms": len(used),
        "registered_voters": sum(r["registered_voters"] for r in streams),
        "voted": sum(ballots[r["version_id"]] for r in used) if used else None,
        "turnout_registered_voters": sum(r["registered_voters"] for r in used) if used else None})


def ballots_of(c: Conn, rows: list[Row]) -> dict[str, int]:
    return {r["version_id"]: int(r["cast_votes"]) for r in c.execute(
        f"""WITH slot AS (SELECT unnest(%(ids)s::text[]) AS version_id, true AS counted), {BALLOTS} SELECT * FROM ballots""",
        {"ids": [r["version_id"] for r in rows if r["counted"]], "figures": True})}


def being_checked(c: Conn, versions: list[str]) -> set[str]:
    """Versions with any vote still being checked, or decided but not counted yet. What someone wrote about them could
    mention the number, so no reason is shown."""
    return {r["id"] for r in c.execute(
        f"""SELECT v.id FROM form_versions v LEFT JOIN forms f ON f.id = v.form_id WHERE v.id = ANY(%s)
             AND ({HIDDEN} OR EXISTS (SELECT 1 FROM proposed_results WHERE version_id = v.id)
               OR (NOT {COUNTED} AND EXISTS (SELECT 1 FROM tasks t WHERE t.version_id = v.id
                 AND t.state IN ('open', 'reviewer') AND t.reason <> 'known' AND t.kind IN ('number', 'whole_form')))
               OR (SELECT count(*) FROM field_results r WHERE r.version_id = v.id
                  AND (r.field LIKE 'candidate%%' OR r.field = ANY(%s)))
               < (SELECT count(*) FROM candidates WHERE seat_id = f.seat_id) + %s)""",
        (versions, ["total", *COUNTS], len(COUNTS) + 1))}


def cell(result: Row | None) -> Row:
    if result is None:
        return BEING_CHECKED
    return {k: result[k] for k in ("as_written", "value", "mark", "settled_by", "under_review")}


def results_of(c: Conn, versions: list[str]) -> dict[str, dict[str, Row]]:
    """The numbers of each version that may be shown. Any field that is not here is still being checked, or would give
    away one that is."""
    found: dict[str, dict[str, Row]] = {v: {} for v in versions}
    for r in c.execute(
        f"""WITH shown AS MATERIALIZED (SELECT v.id, {HIDDEN} AS votes_hidden, {COUNTED} AS counted FROM form_versions v
              LEFT JOIN forms f ON f.id = v.form_id WHERE v.id = ANY(%s))
            SELECT r.* FROM shown JOIN field_results r ON r.version_id = shown.id AND NOT {FIELD_HIDDEN}""",
        (versions,)):
        found[r["version_id"]][r["field"]] = r
    return found
