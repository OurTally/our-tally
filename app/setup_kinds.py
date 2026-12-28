"""The lists that make up an election's setup: the shape of their rows, and the queries that check and save them."""
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.db import Row
from app.errors import Problem

Office = Literal["president", "governor", "senator", "woman_representative", "mp", "mca"]
AreaKind = Literal["country", "county", "constituency", "ward"]
AREA_OF = {"president": "country", "governor": "county", "senator": "county", "woman_representative": "county",
           "mp": "constituency", "mca": "ward"}
MAX_ROWS = 5000

Name = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f]+$")]
Code3 = Annotated[str, Field(pattern="^[0-9]{3}$")]
Code4 = Annotated[str, Field(pattern="^[0-9]{4}$")]
AreaCode = Annotated[str, Field(pattern="^[0-9]{3,4}$")]


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Election(Item):
    name: Name
    held_on: date


class County(Item):
    code: Code3
    name: Name


class Constituency(County):
    county_code: Code3


class Ward(Item):
    code: Code4
    name: Name
    constituency_code: Code3


class Station(Item):
    code: Annotated[str, Field(pattern="^[0-9]{15}$")]
    ward_code: Code4
    centre_code: Code3
    centre_name: Name
    stream: int = Field(ge=1, le=99)
    registered_voters: int = Field(ge=0, le=100_000)

    @model_validator(mode="after")
    def code_agrees(self) -> "Station":
        if self.code[6:] != f"{self.ward_code}{self.centre_code}{self.stream:02}":
            raise ValueError("code does not agree with ward_code, centre_code and stream")
        return self


class Seat(Item):
    office: Office
    area_kind: AreaKind
    area_code: AreaCode
    form_type: Annotated[str, Field(pattern="^3[4-9]A$")]

    @model_validator(mode="after")
    def area_fits(self) -> "Seat":
        if AREA_OF[self.office] != self.area_kind:
            raise ValueError(f"area_kind for {self.office} must be {AREA_OF[self.office]}")
        return self


class Candidate(Item):
    office: Office
    area_code: AreaCode
    ballot_order: int = Field(ge=1, le=200)
    name: Name
    party: Name | None = None


# What every save gives back for each row it touched. Rows that were already right are not touched.
SAVED = "RETURNING old.id IS NULL AS added, to_jsonb(old) AS before, to_jsonb(new) AS after"


@dataclass(frozen=True)
class Kind:
    model: type[Item]
    key: tuple[str, ...]  # what makes a row the same row when it is sent again
    columns: str
    find: str  # looks up what each row `x` names. `problem` says why the row is refused, or is null
    save: str


def _area(model: type[Item], kind: str, parent: str) -> Kind:
    parent_code = "'000'" if parent == "country" else f"x.{parent}_code"
    return Kind(
        model, ("code",), "code text, name text" + ("" if parent == "country" else f", {parent}_code text"),
        f"""SELECT x.*, p.id AS parent_id, CASE
              WHEN p.id IS NULL THEN 'unknown {parent} ' || {parent_code}
              WHEN now.parent_id <> p.id AND EXISTS (SELECT 1 FROM stations s JOIN areas w ON w.id = s.ward_id
                WHERE now.id IN (w.id, w.parent_id)) THEN 'cannot move: its station codes name its present {parent}'
              END AS problem
            FROM x LEFT JOIN areas p ON p.election_id = %(e)s AND p.kind = '{parent}' AND p.code = {parent_code}
            LEFT JOIN areas now ON now.election_id = %(e)s AND now.kind = '{kind}' AND now.code = x.code""",
        f"""INSERT INTO areas AS t (election_id, kind, code, name, parent_id)
            SELECT %(e)s, '{kind}', code, name, parent_id FROM found
            ON CONFLICT (election_id, kind, code) DO UPDATE SET name = excluded.name, parent_id = excluded.parent_id
            WHERE (t.name, t.parent_id) IS DISTINCT FROM (excluded.name, excluded.parent_id) {SAVED}""")


STATIONS = Kind(
    Station, ("code",),
    "code text, ward_code text, centre_code text, centre_name text, stream int, registered_voters int",
    """SELECT x.*, w.id AS ward_id, CASE WHEN w.id IS NULL THEN 'unknown ward ' || x.ward_code
         WHEN left(x.code, 6) <> cy.code || co.code
           THEN 'code does not agree with the county and constituency of ward ' || x.ward_code END AS problem
       FROM x LEFT JOIN areas w ON w.election_id = %(e)s AND w.kind = 'ward' AND w.code = x.ward_code
       LEFT JOIN areas co ON co.id = w.parent_id LEFT JOIN areas cy ON cy.id = co.parent_id""",
    f"""INSERT INTO stations AS t (election_id, ward_id, code, centre_code, centre_name, stream, registered_voters)
        SELECT %(e)s, ward_id, code, centre_code, centre_name, stream, registered_voters FROM found
        ON CONFLICT (election_id, code) DO UPDATE
          SET centre_name = excluded.centre_name, registered_voters = excluded.registered_voters
        WHERE (t.centre_name, t.registered_voters) IS DISTINCT FROM (excluded.centre_name, excluded.registered_voters)
        {SAVED}""")

SEATS = Kind(
    Seat, ("office", "area_code"), "office office, area_kind area_kind, area_code text, form_type text",
    """SELECT x.*, a.id AS area_id, CASE WHEN a.id IS NULL THEN 'unknown ' || x.area_kind || ' ' || x.area_code
         WHEN now.station_form_type <> x.form_type AND EXISTS (SELECT 1 FROM forms WHERE seat_id = now.id)
           THEN 'the form type is fixed once forms have arrived' END AS problem
       FROM x LEFT JOIN areas a ON a.election_id = %(e)s AND a.kind = x.area_kind AND a.code = x.area_code
       LEFT JOIN seats now ON now.office = x.office AND now.area_id = a.id""",
    f"""INSERT INTO seats AS t (election_id, office, area_id, station_form_type)
        SELECT %(e)s, office, area_id, form_type FROM found
        ON CONFLICT (election_id, office, area_id) DO UPDATE SET station_form_type = excluded.station_form_type
        WHERE t.station_form_type <> excluded.station_form_type {SAVED}""")

# Not one upsert: the database refuses even an unchanged candidate INSERT or name update once a form has arrived.
CANDIDATES = Kind(
    Candidate, ("office", "area_code", "ballot_order"),
    "office office, area_code text, ballot_order int, name text, party text",
    """SELECT x.*, s.id AS seat_id, now.id AS now_id, CASE
         WHEN s.id IS NULL THEN 'no ' || x.office || ' seat in area ' || x.area_code
         WHEN now.name IS DISTINCT FROM x.name
           AND candidates_are_fixed(ARRAY[s.id])
           THEN 'candidates are fixed once forms have arrived; only the party can change' END AS problem
       FROM x LEFT JOIN (SELECT s.id, s.office, a.code FROM seats s JOIN areas a ON a.id = s.area_id
                         WHERE s.election_id = %(e)s) s ON s.office = x.office AND s.code = x.area_code
       LEFT JOIN candidates now ON now.seat_id = s.id AND now.ballot_order = x.ballot_order""",
    f""", renamed AS (UPDATE candidates t SET name = f.name, party = f.party FROM found f
            WHERE t.id = f.now_id AND t.name <> f.name {SAVED}),
        party AS (UPDATE candidates t SET party = f.party FROM found f
            WHERE t.id = f.now_id AND t.name = f.name AND t.party IS DISTINCT FROM f.party {SAVED}),
        fresh AS (INSERT INTO candidates (seat_id, ballot_order, name, party)
            SELECT seat_id, ballot_order, name, party FROM found WHERE now_id IS NULL {SAVED})
        SELECT * FROM renamed UNION ALL SELECT * FROM party UNION ALL SELECT * FROM fresh""")

KINDS = {
    "counties": _area(County, "county", "country"),
    "constituencies": _area(Constituency, "constituency", "county"),
    "wards": _area(Ward, "ward", "constituency"),
    "polling-stations": STATIONS,
    "seats": SEATS,
    "candidates": CANDIDATES,
}


def refuse_rows(bad: list[Row]) -> None:
    if bad:
        raise Problem(422, "bad_rows", f"Nothing was saved. Problems found: {len(bad)}.", rows=bad)


def read_rows(kind: str, payload: Any) -> tuple[dict[int, Row], list[Row]]:
    """Check everything that needs no database. Returns clean rows by their place in the batch, and what is wrong with
    the others."""
    if kind not in KINDS:
        raise Problem(404, "unknown_kind", "There is no such setup list.")
    if not isinstance(payload, list) or not 1 <= len(payload) <= MAX_ROWS:
        raise Problem(422, "bad_batch", f"Send a list of 1 to {MAX_ROWS} rows.")
    spec = KINDS[kind]
    good: dict[int, Row] = {}
    bad: list[Row] = []
    first: dict[tuple[Any, ...], int] = {}
    for n, sent in enumerate(payload):
        try:
            row = spec.model.model_validate(sent).model_dump(mode="json")
        except ValidationError as e:
            bad += [{"row": n, "reason": ": ".join([*map(str, i["loc"]), i["msg"]])} for i in e.errors()]
            continue
        same_as = first.setdefault(tuple(row[k] for k in spec.key), n)
        if same_as == n:
            good[n] = row
        else:
            bad.append({"row": n, "reason": f"same as row {same_as}"})
    return good, bad


def read_election(payload: Any) -> Row:
    try:
        return Election.model_validate(payload).model_dump(mode="json")
    except ValidationError as e:
        reasons = "; ".join(": ".join([*map(str, i["loc"]), i["msg"]]) for i in e.errors())
        raise Problem(422, "invalid_request", reasons) from None


def check_shape(kind: str, payload: Any) -> Any:
    """Clean JSON, ready to store. Refuses the batch when anything is wrong that needs no database to see."""
    if kind == "election":
        return read_election(payload)
    good, bad = read_rows(kind, payload)
    refuse_rows(bad)
    return list(good.values())
