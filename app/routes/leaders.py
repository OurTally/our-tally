"""Who leads in every race of one office, and in how many each party does."""
from fastapi import APIRouter

from app import addresses
from app.called import short_name
from app.db import Conn, Row
from app.parties import party
from app.routes.public import Version, keep
from app.routes.reads import Id, Office, public_reads
from app.routes.spread import part_votes
from app.shown import OPEN_SEAT, SLOTS, election_exists, missing, one, read_all, snapshot
from app.who_leads import compared, ranked

router = APIRouter()
reads = public_reads()
LEVEL = {"country": 0, "county": 1, "constituency": 2, "ward": 3}
VOTED = {"president": 0, "mp": 2, "mca": 3}  # where the seat is voted for. The others: a county
PLACES = f"""WITH {SLOTS}, n AS (SELECT {{part}} AS id, min(seat_id) AS seat_id, count(*) AS forms_total,
      count(*) FILTER (WHERE counted) AS tallied FROM slot GROUP BY 1)
    SELECT a.id, a.code, a.name, n.seat_id, n.forms_total, n.tallied, e.slug AS election_slug,
      array_remove(ARRAY[CASE WHEN c.kind <> 'country' THEN c.slug END, CASE WHEN b.kind <> 'country' THEN b.slug END, a.slug], NULL) AS slugs
    FROM n JOIN areas a USING (id) JOIN elections e ON e.id = a.election_id LEFT JOIN areas b ON b.id = a.parent_id
    LEFT JOIN areas c ON c.id = b.parent_id ORDER BY a.code"""


@reads.get("/elections/{election_id}/leaders")
def leaders(election_id: str, office: Office, area: Id | None = None, v: Version = 0) -> Row:
    """`places` are the races inside `area`, or in the country without it. Where one race covers more than `area`, they are
    the areas directly inside. `leader` is null without votes, when the first two have the same (`tie`), and while only one
    candidate has a number. `called` is the name in the headline of that race. `parties` counts races, so it is empty when there is one race. `led`, `tied` and `behind` count only races with votes, `candidates` all of them. `votes` is null before there are any."""
    return keep(("leaders", election_id, area, office), lambda: _leaders(election_id, office, area))


def _leaders(election: str, office: str, area: int | None) -> Row:
    with snapshot() as c:
        election_exists(c, election)
        races, many = races_in(c, election, office, area)
    return {"places": [place for place, _ in races], "parties": by_party([rows for _, rows in races]) if many else []}


def races_in(c: Conn, election: str, office: str, area: int | None = None) -> tuple[list[tuple[Row, list[Row]]], bool]:
    """Every place with its candidates as they stand, and whether the places are races of their own, not parts of one."""
    here = one(c, "area", """SELECT id, kind::text FROM areas WHERE election_id = %(e)s
                             AND CASE WHEN %(a)s::bigint IS NULL THEN kind = 'country' ELSE id = %(a)s END""", {"e": election, "a": area})
    if here["kind"] == "ward":
        raise missing("area")  # nothing inside it votes for a seat of its own
    read_all(c, here["kind"] == "country")
    above, voted = LEVEL[here["kind"]], VOTED.get(office, 1)
    part = f"slot.inside[{4 - max(above + 1, voted)}]"  # `inside` starts with the ward
    args: Row = {"e": election, "seat": None, "area": here["id"], "office": office}
    places, votes = c.execute(PLACES.format(part=part), args).fetchall(), part_votes(c, part, args)
    names: dict[int, list[Row]] = {}
    for k in c.execute(f"""SELECT k.seat_id, 'candidate_' || k.ballot_order AS candidate, k.name, k.party, e.held_on FROM candidates k
                           JOIN seats s ON s.id = k.seat_id JOIN elections e ON e.id = s.election_id WHERE s.id = ANY(%s) AND {OPEN_SEAT} ORDER BY k.ballot_order""",
                       (list({p["seat_id"] for p in places}),)):
        names.setdefault(k["seat_id"], []).append(k)
    for p in places:
        p["address"] = addresses.area(p.pop("election_slug"), office, p.pop("slugs"))
    known = [standing(p, names.get(p["seat_id"], []), votes.get(p["id"], {})) for p in places]
    return known, voted > above and len(known) > 1


def standing(p: Row, names: list[Row], votes: Row) -> tuple[Row, list[Row]]:
    """The place, and its candidates in the order they stand."""
    rows = ranked([{**k, "ai_agreed": votes.get(k["candidate"]), "people_confirmed": None} for k in names])
    known = judged(rows)
    tie = known and len(rows) > 1 and rows[0]["votes"] == rows[1]["votes"]
    first = rows[0] if known and not tie else None
    return {**p, "tie": tie, "leader": first and {
        "name": first["name"], "called": short_name(first, rows), "party": party(first["party"], first.get("held_on")), "votes": first["votes"],
        "ahead_by": first["votes"] - rows[1]["votes"] if len(rows) > 1 else None}}, rows


def judged(rows: list[Row]) -> bool:
    return bool(rows and rows[0]["votes"]) and compared(rows)


def by_party(races: list[list[Row]]) -> list[Row]:
    """Independent candidates are one line, each of them counted."""
    found: dict[str, Row] = {}
    for rows in races:
        for k in rows:
            p = party(k["party"], k.get("held_on"))
            n = found.setdefault(p["key"], {**p, "candidates": 0, "led": 0, "tied": 0, "behind": 0, "votes": None})
            n["candidates"] += 1
            if k["votes"] is not None:
                n["votes"] = (n["votes"] or 0) + k["votes"]
            if not judged(rows):
                continue
            level = sum(x["votes"] == rows[0]["votes"] for x in rows) > 1
            n["behind" if k["votes"] != rows[0]["votes"] else "tied" if level else "led"] += 1
    return sorted(found.values(), key=lambda p: (-p["led"], -p["tied"], -p["candidates"], p["key"]))


router.include_router(reads)
