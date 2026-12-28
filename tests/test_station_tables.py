"""Ward and constituency forms whose table goes on over several pages."""
from itertools import pairwise
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest

from app.workers import images, preprocess, station_table
from app.workers.station_table import ROWS, Table

PAGE = np.zeros((10, 10, 3), np.uint8)


@pytest.mark.parametrize("stations", [1, ROWS, ROWS + 1, 2 * ROWS, 2 * ROWS + 7])
def test_every_row_is_whole_in_exactly_one_picture(stations: int) -> None:
    lines = [100, 300, *range(332, 333 + 32 * (stations - 1), 32)]
    pieces = Table((0, 90, 1000, lines[-1] + 10), lines, True).pieces()
    for top, bottom in list(pairwise(lines))[1:]:
        assert sum(any(a <= top and bottom <= b for a, b in piece) for piece in pieces) == 1
    assert all(piece[0][0] == 90 and piece[0][1] >= lines[1] for piece in pieces), "the headings are above each"


@pytest.mark.parametrize(("last", "above", "ends"), [
    (["", "TOTAL", "73,480"], ["018091045707301", "JM HOSPITAL", "071"], True), (["", "", "73,480"], ["018091045707301", "JM", "071"], True),
    (["018091045707301", "JM HOSPITAL", "071"], ["018091045707201", "KAHONGE", "089"], False),
    (["", "", ""], ["018091045707301", "JM HOSPITAL", "071"], False),
])  # fmt: skip
def test_the_totals_row_is_known_by_its_word_or_its_missing_code(monkeypatch: pytest.MonkeyPatch, last: Any, above: Any, ends: bool) -> None:
    monkeypatch.setattr(station_table, "read", lambda cell: cell)
    assert station_table.ends_with_totals([last, above]) == ends


@pytest.mark.parametrize(("totals", "read", "whole"), [([False, True, True], 2, True), ([True, False], 1, True),
                                                       ([False, False], 2, False), ([False, None], 2, False)])
def test_pages_are_read_up_to_the_totals_and_a_missing_end_fails_the_gate(
        monkeypatch: pytest.MonkeyPatch, totals: list[bool | None], read: int, whole: bool) -> None:
    pages = [preprocess.Page(PAGE, [], why="no table" if t is None else "", stations=None if t is None else Table((0, 0, 9, 9), [0, 1, 2], t))
             for t in totals]
    monkeypatch.setattr(images, "open_page", lambda data, kind, number=0: (number, len(pages)))
    monkeypatch.setattr(preprocess, "find", lambda form, image: pages[image])
    form: Any = SimpleNamespace(form_type="35B", media_type="application/pdf")
    first: Any = 0
    found = preprocess.find_all(form, b"", first, len(pages))
    assert len(found) == read and any(p.why for p in found) != whole


def drawn(lean: float) -> np.ndarray:
    """A table of 30 stations and 9 candidates on a page whose upright lines lean, as some scanners leave it."""
    page = np.full((2400, 1700, 3), 255, np.uint8)
    rows, columns = [200, 340, *range(370, 370 + 30 * 30, 30)], [100, 300, 600, *range(700, 700 + 11 * 80, 80)]
    for y in rows:
        cv2.line(page, (columns[0], y), (columns[-1], y), (0, 0, 0), 2)
    for x in columns:
        cv2.line(page, (x, rows[0]), (x, rows[-1]), (0, 0, 0), 2)
    return cv2.warpAffine(page, np.array([[1, lean, 0], [0, 1, 0]], float), (1700, 2400), borderValue=(255, 255, 255))


def test_a_table_that_leans_is_squared_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Form 35B of Mbeere North, 27 November 2025: its rows were level while its columns leaned."""
    monkeypatch.setattr(station_table, "ends_with_totals", lambda rows: True)
    straight, leaning = drawn(0), drawn(0.02)
    assert station_table.square(straight) is straight and len(station_table.find_station_tables(straight, 9)) == 1
    assert not station_table.find_station_tables(leaning, 9)
    (table,) = station_table.find_station_tables(images.clean(station_table.square(leaning)), 9)
    assert len(table.rows) == 32


def test_a_table_is_squared_up_only_on_the_page_that_is_upright(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sideways, page 2 of that form seemed to hold a table of 10 rows, and the page was taken as it lay."""
    monkeypatch.setattr(station_table, "ends_with_totals", lambda rows: True)
    form: Any = SimpleNamespace(form_type="35B", names=dict.fromkeys(range(9), "X"))
    page = drawn(0.02)
    assert preprocess.with_tables(form, page, []) is None
    found = preprocess.with_tables(form, page, [], True)
    assert found and found.stations and len(found.stations.rows) == 32
