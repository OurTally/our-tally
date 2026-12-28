"""The addresses of public pages, and what each of them is about. The names in them are made once, by
db/schema/8_addresses.sql. The name a page shows always comes from the database, so no link can make it show another one.

  /2027/president/tana-river/galole/chewani                      an area
  /2027/president/tana-river/galole/chewani/x-primary/stream-2   the form of one stream; no "stream-1" when it is the only one
  /2027/president/tana-river/galole/form-34b                     a form that adds up others"""
from dataclasses import dataclass, field

from app.db import Conn, Row
from app.setup_kinds import Office
from app.shown import OPEN_SEAT, PUBLIC_FORM, missing

OFFICES: tuple[Office, ...] = ("president", "governor", "senator", "woman_representative", "mp", "mca")  # the order on every page
ELECTION = r"(?:20\d\d|by-election-20\d\d-\d\d)(?:-\d+)?"  # fits no address of the API


@dataclass
class Place:
    """`path` holds the county, constituency and ward, as far as the address goes."""

    election: Row
    office: Office
    path: list[Row] = field(default_factory=list)
    station_id: int | None = None
    form_id: str | None = None
    moved: str | None = None  # the address it should have been


def area(election_slug: str, office: str, slugs: list[str]) -> str:
    return "/" + "/".join([election_slug, office.replace("_", "-"), *slugs])


def stream(election_slug: str, office: str, slugs: list[str], number: int, streams: int) -> str:
    """`slugs` ends with the one of the station."""
    return area(election_slug, office, slugs) + (f"/stream-{number}" if streams > 1 else "")


def form(c: Conn, form_id: str) -> str | None:
    """The address of a form's page. Null when there is no such form in public."""
    f = c.execute(
        f"""SELECT e.slug AS election, s.office::text, f.form_type, st.stream, st.slug, coalesce(st.ward_id, f.area_id) AS area_id,
             (SELECT count(*) FROM stations x WHERE x.ward_id = st.ward_id AND x.slug = st.slug) AS streams
           FROM forms f JOIN elections e ON e.id = f.election_id JOIN seats s ON s.id = f.seat_id
           LEFT JOIN stations st ON st.id = f.station_id WHERE f.id = %s AND {PUBLIC_FORM}""", (form_id,)).fetchone()
    if not f:
        return None
    slugs = [a["slug"] for a in above(c, f["area_id"])]
    if f["slug"]:
        return stream(f["election"], f["office"], [*slugs, f["slug"]], f["stream"], f["streams"])
    return area(f["election"], f["office"], [*slugs, f"form-{f['form_type'].lower()}"])


def above(c: Conn, area_id: int) -> list[Row]:
    """The county, the constituency and the ward down to this area, without the country."""
    return c.execute(
        """WITH RECURSIVE up AS (SELECT a.*, 1 AS n FROM areas a WHERE id = %s
             UNION ALL SELECT a.*, up.n + 1 FROM areas a JOIN up ON a.id = up.parent_id)
           SELECT id, kind::text, name, slug FROM up WHERE kind <> 'country' ORDER BY n DESC""", (area_id,)).fetchall()


def find(c: Conn, election: str, rest: str) -> Place:
    """What an address is about. Anything that does not fit exactly is not found."""
    wanted = rest.strip("/").split("/")
    office = wanted.pop(0).replace("-", "_")
    e = c.execute("SELECT id, name, held_on, slug FROM elections WHERE slug = %s AND status <> 'draft'", (election,)).fetchone()
    if not e or office not in OFFICES or not c.execute(
            f"SELECT 1 FROM seats s WHERE s.election_id = %s AND s.office = %s::office AND {OPEN_SEAT} LIMIT 1", (e["id"], office)).fetchone():
        raise missing("page")
    place = Place(e, office)
    parent = c.execute("SELECT id FROM areas WHERE election_id = %s AND kind = 'country'", (e["id"],)).fetchone()
    while wanted and parent and len(place.path) < 3 and not wanted[0].startswith("form-"):
        parent = c.execute("SELECT id, kind::text, name, slug FROM areas WHERE parent_id = %s AND slug = %s",
                           (parent["id"], wanted.pop(0))).fetchone()
        if not parent:
            raise missing("page")
        place.path.append(parent)
    if not wanted:
        return place
    if wanted[0].startswith("form-") and len(wanted) == 1 and parent:
        place.form_id = _derived(c, place, parent["id"], wanted[0].removeprefix("form-").upper())
        return place
    return _station(c, place, wanted)


def _derived(c: Conn, place: Place, area_id: int, form_type: str) -> str:
    found = c.execute(
        f"""SELECT f.id FROM forms f JOIN seats s ON s.id = f.seat_id WHERE f.election_id = %s AND s.office = %s::office AND {OPEN_SEAT}
             AND f.area_id = %s AND f.form_type = %s""", (place.election["id"], place.office, area_id, form_type)).fetchone()
    if not found:
        raise missing("form")
    return str(found["id"])


def _station(c: Conn, place: Place, wanted: list[str]) -> Place:
    if len(place.path) != 3 or len(wanted) > 2:
        raise missing("page")
    streams = c.execute("SELECT id, stream, slug FROM stations WHERE ward_id = %s AND slug = %s ORDER BY stream",
                        (place.path[2]["id"], wanted[0])).fetchall()
    if len(wanted) == 1 and len(streams) > 1:  # which one? The page of the ward lists them
        place.moved = area(place.election["slug"], place.office, [a["slug"] for a in place.path])
        return place
    one = next((s for s in streams if len(wanted) == 1 or wanted[1] == f"stream-{s['stream']}"), None)
    if not one:
        raise missing("polling station")
    if len(wanted) == 2 and len(streams) == 1:
        place.moved = area(place.election["slug"], place.office, [*(a["slug"] for a in place.path), wanted[0]])
        return place
    place.station_id = one["id"]
    form = c.execute(
        f"""SELECT f.id FROM forms f JOIN seats s ON s.id = f.seat_id WHERE f.station_id = %s AND s.office = %s::office AND {OPEN_SEAT}""",
        (one["id"], place.office)).fetchone()
    place.form_id = form["id"] if form else None
    return place
