"""In doubt a volunteer sees more of the form, but never a candidate's name. Drawn pages."""
from dataclasses import replace

import cv2
import numpy as np
import pytest
from row_kit import drawn, write

from app.workers import cuts, ink, layout
from app.workers.images import Image


def lined() -> tuple[Image, layout.Block]:
    page, block = drawn()
    for y in (153, 247, 341, 435):
        cv2.line(page, (240, y), (860, y), (0, 0, 0), 3)
    for x in (300, 860):
        cv2.line(page, (x, 153), (x, 435), (0, 0, 0), 3)
    return page, block


def ink_pictures(page: Image, block: layout.Block) -> dict[str, Image]:
    return cuts.one_number(page, block, ink.look(page, block))


def width(page: Image, block: layout.Block) -> int:
    return int(cuts.one_number(page, block, ink.look(page, block))["b"].shape[1])


def test_in_doubt_people_see_the_whole_row(monkeypatch: pytest.MonkeyPatch) -> None:
    page, block = lined()
    write(page, "227", 700, 319)
    assert width(page, block) < 400
    monkeypatch.setattr(cuts, "around_number", lambda *_: (745, 880))  # the first digit is cut
    assert width(page, block) > 580
    monkeypatch.setattr(cuts, "around_number", lambda *_: (500, 660))  # the number is not there at all
    assert width(page, block) > 580


def test_when_the_rows_do_not_fit_the_printed_lines_people_see_the_table() -> None:
    page, block = lined()
    write(page, "227", 700, 319)
    moved = replace(block, centers=tuple(c + 45 for c in block.centers))
    assert cuts.one_number(page, moved, ink.look(page, moved))["b"].shape[0] > 3 * 94


def test_people_do_not_see_the_name() -> None:
    page, block = lined()
    block = replace(block, text_end=130)
    cv2.rectangle(page, (20, 180), (125, 410), (0, 0, 255), -1)  # where the names are printed
    write(page, "000", 700, 319)
    write(page, "14", 160, 413)  # written before the box
    moved = replace(block, centers=tuple(c + 45 for c in block.centers))
    for b in (block, moved):
        seen = ink.look(page, b)
        for picture in (*cuts.one_number(page, b, seen).values(), *cuts.whole_rows(page, b, seen).values()):
            assert not ((picture[:, :, 2] > 200) & (picture[:, :, 0] < 60)).any()
    rows = cuts.whole_rows(page, block, ink.look(page, block))
    assert rows["c"].shape[1] > rows["b"].shape[1] + 90  # the 14 is in the picture


def test_writing_that_the_ink_check_missed_is_not_shown_as_an_empty_box() -> None:
    page, block = drawn()
    for y in (153, 247, 341, 435):
        cv2.line(page, (240, y), (980, y), (0, 0, 0), 3)
    write(page, "00", 820, 319)  # the paper is not flat: the box ends further right than where we think
    seen = replace(ink.look(page, block), empty=["b"])
    picture = cuts.one_number(page, block, seen)["b"]
    pen = [int((abs(p.astype(int) - (60, 30, 30)).max(axis=2) < 9).sum()) for p in (picture, page)]
    assert pen[0] == pen[1] > 500  # no digit is cut


def test_a_long_line_through_several_boxes_is_shown_whole_with_the_asked_box_marked() -> None:
    page, block = lined()
    write(page, "227", 700, 225)
    for x in (310, 850):
        cv2.line(page, (580, 250), (x, 430), (60, 30, 30), 5)  # from the top of b to the bottom of c
    pictures = ink_pictures(page, block)
    assert pictures["a"].shape[0] < 200  # a number of its own
    for field, center in (("b", 294), ("c", 388)):
        picture = pictures[field]
        dark = (picture.max(axis=2) < 170).any(axis=1)
        assert picture.shape[0] > 3 * 94 and dark.sum() > 180  # both boxes and all of the line
        blue = np.flatnonzero(((picture[:, :, 0] > 190) & (picture[:, :, 2] < 20)).any(axis=1))
        top = max(0, int(294 - 1.6 * 94))
        assert abs(blue.min() + blue.max() - 2 * (center - top)) < 6  # the brackets are around the asked box
        assert page[top + 40, 580].tolist() == [235] * 3  # the form itself is untouched


def test_a_line_from_an_empty_box_to_a_number_above_the_table_shows_that_number() -> None:
    page, block = lined()
    write(page, "001", 740, 145)
    cv2.line(page, (305, 245), (735, 135), (60, 30, 30), 4)
    picture = ink_pictures(page, block)["a"]
    ones = picture[:90, -260:].max(axis=2) < 140  # not faded away
    assert ones.sum() > 500


def test_the_wider_picture_of_a_long_box_is_short_enough_to_be_seen_at_once() -> None:
    page = np.full((700, 1700, 3), 235, np.uint8)
    for y in (153, 247, 341, 435):
        cv2.line(page, (240, y), (1500, y), (0, 0, 0), 3)
    block = layout.Block(("a", "b", "c"), (200, 294, 388), 94, (0, 300), (300, 1500), 230, 1650)
    write(page, "00", 1460, 319)  # over the right border
    seen = replace(ink.look(page, block), empty=["b"])
    picture = cuts.one_number(page, block, seen)["b"]
    assert 4 < picture.shape[1] / picture.shape[0] <= 5  # the page lets longer pictures slide
    assert cuts.whole_rows(page, block, seen)["b"].shape[1] > 1300
