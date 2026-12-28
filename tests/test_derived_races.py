"""A ward form and its stations changing at the same moment."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from derived_kit import Ward, row, ward
from settle_kit import (
    answers,
    cells,
    n,
    race,
    settle_ready,
    tally,
    votes,
)

from app import derived, settle
from app.db import Conn, tx
from app.settling.asking import add_task

__all__ = ["ward"]


@pytest.mark.parametrize("_", range(5))
def test_reading_a_ward_form_while_its_stations_settle(_: int) -> None:
    ward = Ward(settled=0)
    with tx() as c:
        for v in ward.versions:
            settle_ready(c, v)

    def read(c: Conn) -> None:
        derived.store_rows(c, ward.b, ward.rows(row(200, 70, 30, 100, 3)))
        derived.compare_form(c, ward.b)

    race(read, *(lambda c, v=v: settle.settle_ai(c, v, 1, votes()) for v in reversed(ward.versions)))
    assert ward.compared() == {ward.codes[0]: ("differs", ["candidate_1", "candidate_2"]), ward.codes[1]: ("matches", [])}
    assert tally(ward) == 120


@pytest.mark.parametrize("change", ["compare", "read", "replace", "reprocess"])
def test_a_station_settling_never_deadlocks_with_its_ward_form(ward: Ward, change: str) -> None:
    ward.read(ward.rows())
    a = ward.versions[0]
    with tx() as c:
        task = add_task(c, a, "number", "rejected", "doubt")
        answers(c, task, {"rejected": n(3)}, 3)
    locked = threading.Event()

    def station() -> None:
        with tx() as c:
            settle.lock_version(c, a)
            locked.set()
            time.sleep(0.2)
            assert settle.settle_task(c, task, cells({"rejected": n(3)}), "people", "r")

    with ThreadPoolExecutor(1) as threads:
        done = threads.submit(station)
        locked.wait(5)
        with tx() as c:
            if change == "compare":
                derived.compare_form(c, ward.b)
            elif change == "read":
                derived.store_rows(c, ward.b, ward.rows())
            elif change == "replace":
                ward.publish(c, ward.b_form)
            else:
                settle.reprocess(c, ward.b, "r")
        done.result(10)


@pytest.mark.parametrize("_", range(5))
def test_a_register_change_never_deadlocks_with_a_ward_form(_: int) -> None:
    ward = Ward(settled=0, stations=8)
    ward.read([(code, row()) for code in ward.codes])
    race(*(lambda c: settle.register_changed(c, *ward.stations) for _ in range(3)), *(lambda c: derived.compare_form(c, ward.b) for _ in range(3)))
