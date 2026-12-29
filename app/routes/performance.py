"""How each party does in a whole election: seat by seat, and by region and county."""
from fastapi import APIRouter

from app.addresses import OFFICES
from app.db import Row
from app.parties import facts, party
from app.routes.leaders import by_party, races_in, standing
from app.routes.public import Version, keep
from app.routes.reads import public_reads
from app.shown import election_exists, missing, snapshot

router = APIRouter()
reads = public_reads()
# The provinces of before 2013, which people still use as regions. The number is the last county code of each.
REGIONS = ((6, "Coast"), (9, "North Eastern"), (17, "Eastern"), (22, "Central"), (36, "Rift Valley"), (40, "Western"), (46, "Nyanza"), (47, "Nairobi"))
Races = list[tuple[Row, list[Row]]]


@reads.get("/elections/{election_id}/parties")
def parties(election_id: str, v: Version = 0) -> Row:
    """`parties` has for each office the figures of `/elections/{id}/leaders`. `offices` says how many races there are, in how
    many votes are tallied (`voted`), and all those `votes`. The president is one race here."""
    return {k: x for k, x in keep(("parties", election_id), lambda: _parties(election_id)).items() if k != "counties"}


@reads.get("/elections/{election_id}/parties/{slug}")
def one_party(election_id: str, slug: str, v: Version = 0) -> Row:
    """One party, and its figures in every county with a seat. For the president the county counts as one place.
    `facts` is what the register of the Registrar of Political Parties says. It is null when the party is not in it."""
    whole = keep(("parties", election_id), lambda: _parties(election_id))
    found = next((p for p in whole["parties"] if p["slug"] == slug), None)
    if not found:
        raise missing("party")
    return {"party": found, "facts": facts(slug), "offices": whole["offices"], "counties": [
        {**{k: x for k, x in a.items() if k != "parties"}, "seats": a["parties"].get(found["key"], {})} for a in whole["counties"]]}


def _parties(election: str) -> Row:
    with snapshot() as c:
        election_exists(c, election)
        all_races = {o: races for o in OFFICES if (races := races_in(c, election, o)[0])}
        names = {a["slug"]: a for a in c.execute(
            "SELECT code, name, slug FROM areas WHERE election_id = %s AND kind = 'county' ORDER BY code", (election,))}
    found: dict[str, Row] = {}
    offices: list[Row] = []
    counties: dict[str, Row] = {slug: {**a, "region": _region(a["code"]), "races": {}, "parties": {}} for slug, a in names.items()}
    for office, races in all_races.items():
        whole = [_together(races)] if office == "president" else races
        figures = by_party([rows for _, rows in whole])
        offices.append({"office": office, "races": len(whole), "voted": sum(bool(p["leader"] or p["tie"]) for p, _ in whole),
                        "votes": sum(p["votes"] or 0 for p in figures)})
        for p in figures:
            found.setdefault(p["key"], {**party_of(p), "seats": {}})["seats"][office] = counts_of(p)
        inside: dict[str, list[list[Row]]] = {}
        for place, rows in races:
            inside.setdefault(place["address"].split("/")[3], []).append(rows)
        for slug, some in inside.items():
            counties[slug]["races"][office] = len(some)
            for p in by_party(some):
                counties[slug]["parties"].setdefault(p["key"], {})[office] = counts_of(p)

    def seats(p: Row, k: str) -> int:
        return sum(n[k] for o, n in p["seats"].items() if o != "president")

    return {"offices": offices, "counties": [a for a in counties.values() if a["races"]],
            "parties": sorted(found.values(), key=lambda p: (-seats(p, "led"), -seats(p, "tied"), -seats(p, "candidates"), p["key"]))}


def _together(places: Races) -> tuple[Row, list[Row]]:
    """One race that covers every place. A candidate without any number has none here too."""
    votes: dict[str, int] = {}
    for _, rows in places:
        for k in rows:
            if k["votes"] is not None:
                votes[k["candidate"]] = votes.get(k["candidate"], 0) + k["votes"]
    return standing({}, [{k: x for k, x in row.items() if k != "votes"} for row in places[0][1]], votes)


def _region(code: str) -> str | None:
    """Null for the voters abroad and in prisons."""
    return next((name for last, name in REGIONS if int(code) <= last), None)


def party_of(p: Row) -> Row:
    return {k: p[k] for k in party(None)}


def counts_of(p: Row) -> Row:
    return {k: p[k] for k in ("candidates", "led", "tied", "behind", "votes")}


router.include_router(reads)
