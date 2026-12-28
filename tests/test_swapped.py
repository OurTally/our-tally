"""Two files that IEBC posted under each other's polling station."""
from typing import Any

import pytest
from psycopg.types.json import Jsonb
from settle_kit import Place, log, reviewer, tally, tasks, version, votes
from settle_kit import settle_ai as ai

from app import settle, swapped
from app.db import tx


@pytest.fixture
def two() -> Place:
    return Place(stations=2)


def on_paper(place: Place, v: str, own: int, seen: int, **other: Any) -> None:
    """The file on station `own` has the codes of station `seen`."""
    code = place.codes[seen]
    prep = {"other_station": own != seen, "qr": code + place_type(v), "ocr": f"POLLING STATION {code} Ward"} | other
    with tx() as c:
        c.execute("UPDATE form_versions SET prep = %s WHERE id = %s", (Jsonb(prep), v))


def place_type(v: str) -> str:
    with tx() as c:
        row = c.execute("SELECT left(form_type, 2) AS t FROM forms WHERE current_version_id = %s", (v,)).fetchone()
    assert row
    return str(row["t"])


def pair(place: Place, **second: Any) -> tuple[str, str]:
    with tx() as c:
        a, b = (place.publish(c, f) for f in place.forms[:2])
    on_paper(place, a, 0, 1)
    on_paper(place, b, 1, 0, **second)
    for v in (a, b):
        with tx() as c:
            settle.advance(c, v, 1, "preprocessed")
            ai(c, v, 1, votes())
    return a, b


def code_of(v: str) -> str | None:
    with tx() as c:
        row = c.execute("SELECT s.code FROM forms f JOIN stations s ON s.id = f.station_id WHERE f.current_version_id = %s", (v,)).fetchone()
    return row["code"] if row else None


def right(v: str) -> bool:
    with tx() as c:
        return swapped.put_right(c, v)


def test_a_swapped_pair_changes_places_and_is_read_again(two: Place) -> None:
    a, b = pair(two)
    assert (tally(two), set(tasks(a, "reviewer"))) == (0, {"station"})
    assert right(b) and (code_of(a), code_of(b)) == (two.codes[1], two.codes[0])
    for v in (a, b):
        assert (version(v)["votes_status"], version(v)["generation"], version(v)["flags"]) == ("received", 2, ["posted_under_other"])
        assert not tasks(v, "reviewer") and "files_swapped" in [r["action"] for r in log(v)]
        assert not right(v), "only once"
    on_paper(two, a, 1, 1)
    with tx() as c:
        settle.advance(c, a, 2, "preprocessed")
        ai(c, a, 2, votes())
    assert (version(a)["votes_status"], tally(two)) == ("ai_agreed", 60)


@pytest.mark.parametrize("second", [
    {"qr": ""}, {"ocr": "POLLING STATION"}, {"ocr": "both"}, {"qr": "own"},
])  # fmt: skip
def test_anything_less_goes_to_a_reviewer(two: Place, second: dict[str, str]) -> None:
    words = {"both": " ".join(two.codes), "own": two.codes[1] + "36"}
    a, b = pair(two, **{k: words.get(x, x) for k, x in second.items()})
    assert not right(a) and not right(b)
    assert (code_of(a), code_of(b), tally(two)) == (two.codes[0], two.codes[1], 0)


def test_never_against_a_reviewer(two: Place) -> None:
    a, b = pair(two)
    reviewer(a, "station", settle.Value(two.codes[0], None, "written"))
    assert not right(a) and not right(b) and tally(two) == 60
