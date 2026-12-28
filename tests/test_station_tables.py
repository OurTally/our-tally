"""Ward and constituency forms whose table goes on over several pages."""
from itertools import pairwise
from types import SimpleNamespace
from typing import Any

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
