"""Finding a polling centre by what people type: accents, apostrophes, punctuation and the order of words do not matter.

The plain names of an election's centres are kept in memory, because going through them there takes a few milliseconds and
in the database a third of a second. They are read again after every approved change to the setup, so they are never old:
once an election is public, that is the only way to change them."""
import re
import unicodedata
from threading import Lock
from typing import Any, NamedTuple

from app.db import Conn

APOSTROPHES = re.compile("['’‘ʼ`´ʻ]")
# How the register shortens words, or writes them in two ways.
SAME = {"sch": "school", "pri": "primary", "prim": "primary", "sec": "secondary", "nurs": "nursery", "mkt": "market",
        "poly": "polytechnic", "center": "centre", "ctr": "centre", "saint": "st"}
MOST_WORDS = 10
MOST_ELECTIONS = 4  # kept at the same time


class Centre(NamedTuple):
    code: str  # the first 13 digits of the codes of its stations
    name: str
    ward_id: int
    inside: frozenset[int]
    text: str  # its plain name, then the names of its areas, with a space before every word


_kept: dict[str, tuple[Any, list[Centre]]] = {}
_reading = Lock()


def words_of(text: str) -> list[str]:
    """"St. Mary’s Café" becomes st, marys, cafe."""
    text = unicodedata.normalize("NFKD", APOSTROPHES.sub("", text.lower()))
    text = "".join(x for x in text if not unicodedata.combining(x))
    return "".join(x if x.isalnum() else " " for x in text).split()


def plain(name: str) -> str:
    return "".join(f" {SAME.get(w, w)}" for w in words_of(name))


def centres(c: Conn, election_id: str) -> list[Centre]:
    """In the order they are shown."""
    changes = c.execute("SELECT count(*) AS n FROM setup_changes WHERE election_id = %s AND state = 'approved'",
                        (election_id,)).fetchone()
    with _reading:
        seen, found = _kept.get(election_id, (None, []))
        if seen != changes:
            around = {r["id"]: r for r in c.execute(
                """SELECT w.id, ARRAY[w.id, co.id, cy.id, cy.parent_id] AS inside, concat_ws(' ', w.name, co.name, cy.name) AS names
                   FROM areas w JOIN areas co ON co.id = w.parent_id JOIN areas cy ON cy.id = co.parent_id
                   WHERE w.election_id = %s AND w.kind = 'ward'""", (election_id,))}
            areas = {k: (frozenset(r["inside"]), plain(r["names"])) for k, r in around.items()}
            found = [Centre(r["code"], r["name"], r["ward_id"], areas[r["ward_id"]][0], f"{plain(r['name'])} |{areas[r['ward_id']][1]}")
                     for r in c.execute("""SELECT left(code, 13) AS code, min(centre_name) AS name, ward_id FROM stations
                                           WHERE election_id = %s GROUP BY 1, 3 ORDER BY 2, 1""", (election_id,))]
            if len(_kept) >= MOST_ELECTIONS:
                _kept.clear()
            _kept[election_id] = (changes, found)
        return found


def search(found: list[Centre], typed: str, area: int | None, enough: int | None = None) -> list[Centre]:
    """Every word must be in the name of the centre or of an area it is in. First the centres whose name begins with what
    was typed, then those where every word begins a word, then those where one is inside a word. With `enough`, the list may
    stop after that many."""
    words = words_of(typed)[:MOST_WORDS]
    if area is not None:
        found = [x for x in found if area in x.inside]
    if not words:
        return [] if typed.strip() else found
    if len(words) == 1 and re.fullmatch("[0-9]{3,15}", words[0]):  # more likely the code of a station than a name
        by_code = [x for x in found if x.code.startswith(words[0][:13])]
        if by_code:
            return by_code
    words = [{"saint": "st", "center": "centre"}.get(w, w) for w in words]
    for word in words:
        found = [x for x in found if word in x.text]
    start, begin = " " + " ".join(words), [f" {w}" for w in words]
    first = [x for x in found if x.text.startswith(start)]
    if enough and len(first) >= enough:
        return first
    good = found
    for w in begin:
        good = [x for x in good if w in x.text]
    first += [x for x in good if not x.text.startswith(start)]
    if enough and len(first) >= enough:
        return first
    have = {x.code for x in first}
    return first + [x for x in found if x.code not in have]
