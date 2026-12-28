"""What must be right before an election and its seats open, and what happens when they do.

An election can open while some of its seats stay closed. The forms of a closed seat are stored, but not read, and the
public sees neither them nor the seat. It opens when an admin confirms its ballot order. The database refuses any reading,
number or task for a seat that is not open (db/schema/9_seats.sql).

An admin confirms two things that the scraper's account cannot say by itself: the ballot order of every seat, because a
wrong order gives votes to the wrong people, and how many areas the election covers, when it is not a general election.
Both are written to the public log and read back from there. Changing a list of candidates ends its confirmation."""
from typing import Any

from psycopg.types.json import Jsonb

from app.db import Conn, Row, audit
from app.errors import Problem

GENERAL_ELECTION = {"counties": 47, "constituencies": 290, "wards": 1450}
FORM_OF = {"president": "34A", "mp": "35A", "mca": "36A", "governor": "37A", "senator": "38A", "woman_representative": "39A"}

LOADED = """SELECT (SELECT count(*) FROM areas WHERE election_id = %(e)s AND kind = 'county') AS counties,
  (SELECT count(*) FROM areas WHERE election_id = %(e)s AND kind = 'constituency') AS constituencies,
  (SELECT count(*) FROM areas WHERE election_id = %(e)s AND kind = 'ward') AS wards,
  (SELECT count(*) FROM stations WHERE election_id = %(e)s) AS polling_stations,
  (SELECT coalesce(sum(registered_voters), 0) FROM stations WHERE election_id = %(e)s) AS registered_voters,
  (SELECT count(*) FROM seats WHERE election_id = %(e)s) AS seats,
  (SELECT count(*) FROM candidates k JOIN seats s ON s.id = k.seat_id WHERE s.election_id = %(e)s) AS candidates"""
PROBLEMS = """
  SELECT 'empty_area' AS code, a.kind || ' ' || a.code AS what FROM areas a
    WHERE a.election_id = %(e)s AND %(seat)s::bigint IS NULL AND a.kind <> 'ward' AND NOT EXISTS (SELECT 1 FROM areas b WHERE b.parent_id = a.id)
  UNION ALL SELECT 'ward_without_stations', 'ward ' || a.code FROM areas a
    WHERE a.election_id = %(e)s AND %(seat)s::bigint IS NULL AND a.kind = 'ward' AND NOT EXISTS (SELECT 1 FROM stations s WHERE s.ward_id = a.id)
  UNION ALL SELECT 'gap_in_ballot_order', s.office || ' ' || a.code FROM seats s JOIN areas a ON a.id = s.area_id
    JOIN candidates k ON k.seat_id = s.id WHERE s.election_id = %(e)s
      AND (%(seat)s::bigint IS NULL OR s.id = %(seat)s) GROUP BY s.id, s.office, a.code HAVING max(k.ballot_order) <> count(*)
  UNION ALL SELECT 'same_person_twice', s.office || ' ' || a.code || ': ' || min(k.name) FROM seats s
    JOIN areas a ON a.id = s.area_id JOIN candidates k ON k.seat_id = s.id WHERE s.election_id = %(e)s
      AND (%(seat)s::bigint IS NULL OR s.id = %(seat)s)
    GROUP BY s.id, s.office, a.code, btrim(lower(regexp_replace(k.name, '[[:space:][:punct:]]+', ' ', 'g'))) HAVING count(*) > 1
  UNION ALL SELECT 'wrong_form_type', s.office || ' ' || a.code || ': ' || s.station_form_type || ', not ' || (%(form_of)s::jsonb->>s.office::text)
    FROM seats s JOIN areas a ON a.id = s.area_id
    WHERE s.election_id = %(e)s AND s.station_form_type <> %(form_of)s::jsonb->>s.office::text
      AND (%(seat)s::bigint IS NULL OR s.id = %(seat)s)
  ORDER BY 1, 2"""

# Every seat with its list, whether an admin confirmed exactly this list and it did not change since, and whether it is open.
BALLOTS = """WITH decided AS MATERIALIZED (
    SELECT DISTINCT ON (detail->>'seat_id') detail->>'seat_id' AS seat_id, action, detail->>'list_sha256' AS sha FROM audit_log
    WHERE action IN ('ballot_order_confirmed', 'ballot_order_changed') AND detail->>'election_id' = %(e)s
    ORDER BY detail->>'seat_id', seq DESC),
  lists AS MATERIALIZED (
    SELECT k.seat_id, jsonb_agg(jsonb_build_object('ballot_order', k.ballot_order, 'name', k.name, 'party', k.party)
      ORDER BY k.ballot_order) AS candidates FROM candidates k JOIN seats s ON s.id = k.seat_id WHERE s.election_id = %(e)s GROUP BY 1)
  SELECT s.id AS seat_id, s.office::text, a.code AS area_code, a.name AS area, l.candidates, s.opened_at IS NOT NULL AS open,
    encode(sha256(convert_to(l.candidates::text, 'UTF8')), 'hex') AS list_sha256,
    coalesce(d.action = 'ballot_order_confirmed' AND d.sha = encode(sha256(convert_to(l.candidates::text, 'UTF8')), 'hex'), false) AS confirmed,
    (SELECT min(f.id) FROM forms f WHERE f.seat_id = s.id AND f.station_id IS NOT NULL AND f.current_version_id IS NOT NULL) AS form_id
  FROM seats s JOIN areas a ON a.id = s.area_id LEFT JOIN lists l ON l.seat_id = s.id LEFT JOIN decided d ON d.seat_id = s.id::text
  WHERE s.election_id = %(e)s ORDER BY s.office, a.code"""


def ballots(c: Conn, election_id: str) -> list[Row]:
    """`form_id` is a real form of that seat, if one was uploaded, to compare the order with."""
    return c.execute(BALLOTS, {"e": election_id}).fetchall()


def expected_areas(c: Conn, election_id: str) -> Row:
    row = c.execute("""SELECT detail->'areas' AS areas FROM audit_log WHERE action = 'expected_areas_set'
                       AND detail->>'election_id' = %s ORDER BY seq DESC LIMIT 1""", (election_id,)).fetchone()
    return row["areas"] if row else dict(GENERAL_ELECTION)


def problems_of(c: Conn, election_id: str, seat_id: int | None = None) -> list[Row]:
    return c.execute(PROBLEMS, {"e": election_id, "seat": seat_id, "form_of": Jsonb(FORM_OF)}).fetchall()


def setup_report(c: Conn, election_id: str) -> Row:
    """What is loaded, and what is missing or wrong. Every seat that is not confirmed gives one problem, and those come last:
    the scraper counts on both to tell them from the others."""
    election = c.execute("SELECT id, name, held_on, status FROM elections WHERE id = %s", (election_id,)).fetchone()
    if not election:
        raise Problem(404, "unknown_election", "There is no such election.")
    loaded = c.execute(LOADED, {"e": election_id}).fetchone() or {}
    expected = expected_areas(c, election_id)
    waiting_seats = [s for s in ballots(c, election_id) if not s["confirmed"] and not s["open"]]
    problems: list[Row] = []
    if not (loaded["polling_stations"] and loaded["seats"]):
        problems.append({"code": "nothing_loaded", "what": "polling stations and seats are both needed"})
    problems += [{"code": "wrong_number_of_areas", "what": f"{kind}: {loaded[kind]} loaded, {n} expected"}
                 for kind, n in expected.items() if loaded[kind] != n]
    problems += problems_of(c, election_id)
    problems += [{"code": "ballot_order_not_confirmed", "what": f"{s['office']} {s['area_code']}"
                  + ("" if s["candidates"] else ": no candidates")} for s in waiting_seats]
    waiting = c.execute(
        """SELECT id, kind, created_at FROM setup_changes WHERE election_id = %s AND state = 'waiting'
           ORDER BY created_at""", (election_id,)).fetchall()
    return {"election": election, "loaded": loaded, "expected_areas": expected,
            "problem_count": len(problems), "problems": problems[:500], "problems_cut": len(problems) > 500,
            "seats_not_confirmed": [{k: s[k] for k in ("seat_id", "office", "area_code")} for s in waiting_seats],
            "waiting_changes": waiting}


def lock_draft(c: Conn, election_id: str) -> None:
    row = c.execute("SELECT status FROM elections WHERE id = %s FOR UPDATE", (election_id,)).fetchone()
    if not row:
        raise Problem(404, "unknown_election", "There is no such election.")
    if row["status"] != "draft":
        raise Problem(409, "not_a_draft", "This election is not a draft.")


def closed_seat(c: Conn, election_id: str, seat_id: int) -> tuple[Row | None, bool]:
    """A seat whose list can still change, and whether its election is open. Locks both."""
    election = c.execute("SELECT status FROM elections WHERE id = %s FOR UPDATE", (election_id,)).fetchone()
    if not election:
        raise Problem(404, "unknown_election", "There is no such election.")
    if election["status"] == "closed":
        raise Problem(409, "election_closed", "This election is closed.")
    c.execute("SELECT 1 FROM seats WHERE id = %s AND election_id = %s FOR NO KEY UPDATE", (seat_id, election_id))
    seat = next((s for s in ballots(c, election_id) if s["seat_id"] == seat_id), None)
    if seat and seat["open"]:
        raise Problem(409, "seat_is_open", "This seat is open already, so its list cannot change here.")
    return seat, election["status"] == "open"


def confirm_order(c: Conn, election_id: str, seat_id: int, list_sha256: str, reason: str) -> bool:
    """`list_sha256` says which list the admin looked at, so a list that changed meanwhile is not confirmed unseen.
    In an open election the seat opens at once. True: it did, and its forms must now be read."""
    seat, election_is_open = closed_seat(c, election_id, seat_id)
    if not seat or not seat["candidates"]:
        raise Problem(404, "not_found", "This election has no such seat with candidates.")
    if seat["list_sha256"] != list_sha256:
        raise Problem(409, "list_changed", "The list of candidates has changed. Look at it again.")
    if not seat["confirmed"]:
        audit(c, "admin", "ballot_order_confirmed", {
            "election_id": election_id, **{k: seat[k] for k in ("seat_id", "office", "area_code", "candidates", "list_sha256")},
            "reason": reason})
    if not election_is_open:
        return False
    if wrong := problems_of(c, election_id, seat_id):
        raise Problem(409, "setup_has_errors", f"This seat still has a problem: {wrong[0]['what']}.")
    open_seats(c, [seat_id])
    audit(c, "admin", "seat_opened", {"election_id": election_id, **{k: seat[k] for k in ("seat_id", "office", "area_code")}})
    return True


def open_seats(c: Conn, seat_ids: list[int]) -> None:
    """Waits for files that are being linked to these seats, so that app.waiting.queue_held finds them."""
    c.execute("SELECT 1 FROM seats WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (seat_ids,))
    c.execute("UPDATE seats SET opened_at = now() WHERE id = ANY(%s)", (seat_ids,))


def remove_candidate(c: Conn, election_id: str, seat_id: int, ballot_order: int, list_sha256: str, reason: str) -> None:
    """Take out a candidate who is not on the ballot. Refused once somebody has read or typed a number for this seat."""
    seat, _ = closed_seat(c, election_id, seat_id)
    gone = next((k for k in (seat or {}).get("candidates") or [] if k["ballot_order"] == ballot_order), None)
    if not seat or not gone:
        raise Problem(404, "not_found", "This seat has no such candidate.")
    if seat["list_sha256"] != list_sha256:
        raise Problem(409, "list_changed", "The list of candidates has changed. Look at it again.")
    fixed = c.execute("SELECT candidates_are_fixed(ARRAY[%s::bigint]) AS yes", (seat_id,)).fetchone()
    if fixed and fixed["yes"]:
        raise Problem(409, "candidates_fixed", "Somebody has read a number of this seat, so its candidates cannot change.")
    c.execute("DELETE FROM candidates WHERE seat_id = %s AND ballot_order = %s", (seat_id, ballot_order))
    audit(c, "admin", "candidate_removed", {
        "election_id": election_id, "seat_id": seat_id, "office": seat["office"], "area_code": seat["area_code"], **gone, "reason": reason})
    order_changed(c, election_id, {seat_id}, {seat_id} if seat["confirmed"] else set())


def order_changed(c: Conn, election_id: str, seat_ids: set[Any], confirmed: set[Any]) -> None:
    """After a change to candidates. Without this row, changing a list and changing it back would look confirmed."""
    for seat_id in sorted(seat_ids & confirmed):
        audit(c, "election setup", "ballot_order_changed", {"election_id": election_id, "seat_id": seat_id})
