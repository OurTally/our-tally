"""Settling when two things happen at the same moment."""
import time

import psycopg
from settle_kit import (
    Place,
    again,
    agreed,
    answers,
    ask,
    cells,
    corrections,
    n,
    new_version,
    one,
    place,
    race,
    read_by,
    result,
    settle_ready,
    tally,
    tasks,
    v,
    value,
    version,
    votes,
)

from app import settle
from app.db import Conn, tx

__all__ = ["again", "agreed", "place", "v"]


def test_candidates_cannot_change_while_the_first_file_arrives(again: int) -> None:
    place = Place()
    with tx() as c:
        seat = place.empty_seat(c)
        form = str(one(c, "INSERT INTO forms (election_id, seat_id, form_type, station_id) VALUES (%s, %s, '35A', %s) RETURNING id",
                       place.election, seat, place.stations[0])["id"])  # fmt: skip
        new = new_version(c)
        c.execute("UPDATE elections SET status = 'open' WHERE id = %s", (place.election,))  # in a draft both may happen
    order: list[str] = []

    def link(c: Conn) -> None:
        settle.make_current(c, form, new)
        order.append("linked")
        time.sleep(0.03)

    def edit(c: Conn) -> None:
        c.execute("INSERT INTO candidates (seat_id, ballot_order, name) VALUES (%s, 1, 'late')", (seat,))
        order.append("edited")
        time.sleep(0.03)

    try:
        race(link, edit)
    except psycopg.errors.CheckViolation:
        assert order == ["linked"]
    else:
        assert order == ["edited", "linked"]


def test_two_answers_for_one_field_only_one_wins(again: int, agreed: str) -> None:
    task = ask(agreed, "rejected")
    assert task
    with tx() as c:
        for x in (7, 8):
            read_by(c, agreed, 1, f"model {x}", {"rejected": n(x)}, picture="marked")
        answers(c, task, {"rejected": n(7)}, 5)
        answers(c, task, {"rejected": n(8)}, 5)
    won: list[bool] = []
    race(*(lambda c, x=x: won.append(settle.settle_task(c, task, cells({"rejected": n(x)}), "people", "r")) for x in (7, 8)))
    assert sorted(won) == [False, True]
    assert value(agreed, "rejected") in (7, 8)
    assert len(corrections(agreed)) == 1


def test_two_ai_results_only_one_wins(again: int, v: str) -> None:
    won: list[bool] = []
    with tx() as c:
        settle_ready(c, v)
    race(*(lambda c: won.append(settle.settle_ai(c, v, 1, votes())) for _ in range(2)))
    assert sorted(won) == [False, True]


def test_replacement_racing_settlement(again: int, place: Place, v: str) -> None:
    with tx() as c:
        new = new_version(c)
        settle_ready(c, v)
    won: list[bool] = []
    race(lambda c: won.append(settle.settle_ai(c, v, 1, votes())), lambda c: settle.make_current(c, place.forms[0], new))
    assert (value(v, "candidate_1") == 60) == won[0]
    assert tally(place) == 0
    with tx() as c:
        assert settle.is_current(c, new)
    assert tasks(v) == {}


def test_reprocess_racing_an_answer(again: int, agreed: str) -> None:
    task = ask(agreed, "candidate_1", "report")
    assert task
    with tx() as c:
        answers(c, task, {"candidate_1": n(60)}, 5)
    won: list[bool] = []
    race(lambda c: won.append(settle.settle_task(c, task, cells({"candidate_1": n(60)}), "people", "r")),
         lambda c: settle.reprocess(c, agreed, "r"))  # fmt: skip
    row, now = result(agreed, "candidate_1"), version(agreed)
    assert (now["votes_status"], now["generation"]) == ("received", 2)
    assert (row is not None) == won[0] == (tasks(agreed) == {})


def test_reports_racing_make_one_task(again: int, agreed: str) -> None:
    ids: list[str | None] = []
    race(*(lambda c: ids.append(settle.open_task(c, agreed, "number", "total", "report")) for _ in range(4)))
    assert len(set(ids)) == 1 and ids[0]


def test_register_change_racing_a_settlement(again: int, place: Place, v: str) -> None:
    with tx() as c:
        settle_ready(c, v)

    def lower(c: Conn) -> None:
        c.execute("UPDATE stations SET registered_voters = 90 WHERE id = %s", (place.stations[0],))
        settle.register_changed(c, place.stations[0])

    try:
        race(lambda c: settle.settle_ai(c, v, 1, votes()), lower)
    except ValueError:
        pass  # the register came first, so the numbers no longer pass the checks
    assert tally(place) == 0


def test_register_changes_for_many_stations_never_deadlock_with_settlements(again: int, place: Place) -> None:
    ids = [int(s) for s in place.stations]
    race(lambda c: settle.register_changed(c, *ids), lambda c: settle.register_changed(c, *reversed(ids)))
