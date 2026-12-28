"""A scan that ends in the middle of the numbers: a digit is gone, and volunteers would type the ones that are left."""
import cv2
import numpy as np
import pytest
from worker_kit import GOOD, ONE, TWO, Models, Place, models, one, place

from app import settle
from app.db import tx
from app.workers import border, first_pass
from app.workers.layout import Block

__all__ = ["models", "place"]
CUT = ["candidate_1", "candidate_2", "total"]
STEP, LEFT, RIGHT = 90, 200, 900


def column(end: int, digits_end: int) -> tuple[np.ndarray, Block]:
    """A number column on tinted paper. Beyond `end` the scan is white, as IEBC's scanner leaves it."""
    page = np.full((700, 1100, 3), 225, np.uint8)
    for y in range(100, 100 + 6 * STEP, STEP):
        cv2.line(page, (0, y), (1100, y), (40, 40, 40), 2)
    cv2.line(page, (RIGHT, 100), (RIGHT, 100 + 5 * STEP), (40, 40, 40), 3)
    for row in range(5):
        for n in range(3):
            cv2.ellipse(page, (digits_end - 25 - 65 * n, 145 + row * STEP), (22, 28), 0, 0, 360, (120, 30, 20), 5)
    page[:, end:] = 255
    fields = tuple(f"candidate_{i}" for i in range(1, 6))
    right = RIGHT if end > RIGHT else page.shape[1]
    return page, Block(fields, tuple(145.0 + STEP * i for i in range(5)), STEP, (0, LEFT), (LEFT, right), LEFT, page.shape[1])


@pytest.mark.parametrize(("end", "digits_end", "cut"), [
    (1100, 880, False),  # the whole table is there
    (860, 890, True),  # the last digit is cut through
    (890, 800, False),  # only the border is gone: every digit is there
])
def test_digits_that_run_off_the_paper(end: int, digits_end: int, cut: bool) -> None:
    assert border.cut_off(*column(end, digits_end)) is cut


def tasks(version: str) -> dict[str, str]:
    with tx() as c:
        return {r["field"]: r["state"] for r in c.execute("SELECT field, state FROM tasks WHERE version_id = %s", (version,))}


@pytest.mark.parametrize(("cut", "who"), [([], "open"), (CUT, "reviewer")])
def test_a_reviewer_and_no_volunteer_gets_a_number_that_is_cut_off(place: Place, cut: list[str], who: str) -> None:
    version = place.ready(cut_off=cut)
    with tx() as c:
        settle.open_task(c, version, "number", "candidate_1", "doubt")
        settle.open_task(c, version, "number", "rejected", "doubt")
    assert tasks(version)["candidate_1"] == who
    assert tasks(version)["rejected"] == "open"  # that box is whole
    with tx() as c:
        settle.open_task(c, version, "whole_form", "whole_form", "doubt")
    assert tasks(version)["whole_form"] == who


def test_a_cut_form_that_ai_read_whole_is_tallied(place: Place, models: Models) -> None:
    version = place.ready(cut_off=CUT)
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    first_pass.step(version, 1)
    with tx() as c:
        assert one(c, "SELECT votes_status AS s FROM form_versions WHERE id = %s", version)["s"] == "ai_agreed"


def test_what_is_read_beside_the_cut_is_kept(place: Place, models: Models) -> None:
    """No model can read a candidate, and says so. The boxes further left are whole, and tie this form to IEBC's B form."""
    version = place.ready(cut_off=CUT)
    seen = GOOD | dict.fromkeys(CUT, "?")
    models.answers = {ONE: [seen], TWO: [seen]}
    first_pass.step(version, 1)
    with tx() as c:
        rows = c.execute("""SELECT x.value FROM readings r JOIN reading_values x ON x.reading_id = r.id
                            WHERE r.version_id = %s AND x.field = 'valid' AND NOT r.raw ? 'unusable'""", (version,)).fetchall()
    assert [r["value"] for r in rows] == [100, 100]
