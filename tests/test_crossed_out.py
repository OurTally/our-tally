"""One pen line through the boxes for rejected, objected and disputed ballots."""
import types
from typing import Any

import cv2
import numpy as np
import pytest
from settle_kit import ask, people
from worker_kit import FIELDS, GOOD, NUMBERS, ONE, TWO, Models, Place, both_steps, escalate, models, one, place, state

from app.checks import NOT_READ, Value
from app.db import tx
from app.workers import first_pass, prompts
from app.workers.agreeing import Reading, weigh
from app.workers.layout import COUNTS, Block
from app.workers.lines import crossed_out

__all__ = ["models", "place"]
P = 60  # the height of a row
BLOCK = Block(COUNTS, tuple(100.0 + P * i for i in range(5)), float(P), (20, 400), (400, 700), 400, 740)
REJECTED = 1  # its row


def paper(*strokes: tuple[tuple[int, int], tuple[int, int]], thick: int = 4) -> Any:
    """The boxes, and pen strokes in rows and tenths of a row from the middle of "rejected"."""
    page = np.full((460, 760, 3), 255, np.uint8)
    for i in range(6):
        cv2.line(page, (20, 70 + P * i), (700, 70 + P * i), (0, 0, 0), 2)
    for x in (400, 700):
        cv2.line(page, (x, 70), (x, 370), (0, 0, 0), 2)
    for (x0, y0), (x1, y1) in strokes:
        cv2.line(page, (x0, int(100 + P * (REJECTED + y0 / 10))), (x1, int(100 + P * (REJECTED + y1 / 10))), (90, 30, 30), thick)
    return page


@pytest.mark.parametrize(("strokes", "through"), [
    ([((660, -5), (420, 25))], True), ([((550, -5), (420, 25)), ((550, -5), (690, 25))], True),  # one slanting line, and a roof
    ([((560, -4), (545, 4))], False), ([((560, -4), (540, 8))], False),  # a 1, and one that hangs over the border
    ([((660, -5), (420, 25)), ((480, -3), (475, 3))], False),  # a line and a 1 beside it
    ([((420, 0), (680, 0))], False), ([], False),  # a dash inside the box, and nothing
    ([((560, -4), (540, 4)), ((536, -4), (560, -4)), ((535, 6), (490, 24))], False),  # a 7, and a stroke that starts below it
    ([((560, -4), (500, 25)), ((530, -4), (560, -4))], False),  # a 7 with a long tail
    ([((560, -5), (530, 25)), ((566, -3), (562, 3))], False), ([((660, -5), (420, 25)), ((694, -3), (694, 3))], False),  # a 1 close by
    ([((660, -5), (420, 25)), ((620, -2), (620, 2))], False),  # a 1 on the line
    ([((560, -4), (540, 4)), ((573, -4), (553, 4)), ((544, 5), (494, 24))], False),  # an 11 with a stroke below it
    ([((560, -4), (540, 4)), ((531, 5), (490, 24))], False),  # a 1, and a stroke that goes on beside it
    ([((560, -4), (540, 4)), ((535, 5), (490, 24)), ((580, -4), (560, 4)), ((555, 5), (510, 24))], False),  # an 11 with two tails
    ([((560, -4), (510, 24)), ((553, -3), (553, 3))], False)])  # a line drawn over a 1
def test_only_a_line_that_runs_on_through_the_next_box_counts(strokes: Any, through: bool) -> None:
    assert ("objected" in crossed_out(paper(*strokes), BLOCK).get("rejected", [])) == through


@pytest.mark.parametrize(("strokes", "through"), [
    ([((550, -4), (404, 23)), ((552, -4), (696, 23))], True),  # a roof that leaves the last box through its sides
    ([((550, -4), (440, 23)), ((552, -4), (660, 23))], False),  # it ends inside the last box
    ([((550, -4), (404, 19)), ((552, -4), (696, 19))], False),  # it leaves before the middle of the last box
    ([((550, 6), (404, 23)), ((552, 6), (696, 23))], False)])  # it starts below the rejected ballots
def test_a_line_may_leave_the_last_box_through_its_side(strokes: Any, through: bool) -> None:
    assert ({"objected", "disputed"} <= {*crossed_out(paper(*strokes), BLOCK).get("rejected", [])}) == through


@pytest.mark.parametrize(("strokes", "start", "end"), [
    ([((660, -5), (420, 25))], (480, 150), (480, 176)),  # a 1
    ([((560, -4), (540, 4)), ((535, 5), (490, 24))], (530, 136), (560, 136)),  # the bar of a 7
    ([((560, -4), (470, 24))], (530, 134), (560, 134)),  # the same close to the printed line
    ([((560, -4), (540, 4)), ((535, 5), (490, 24))], (698, 136), (698, 184))])  # a 1 on the border
def test_a_thin_stroke_beside_the_line_counts_as_writing(strokes: Any, start: tuple[int, int], end: tuple[int, int]) -> None:
    page = paper(*strokes)
    cv2.line(page, start, end, (90, 30, 30), 1)
    assert "rejected" not in crossed_out(page, BLOCK)


@pytest.mark.parametrize(("start", "end", "crossed"), [((580, 136), (680, 136), True), ((580, 136), (615, 136), False), ((580, 160), (640, 160), False)])
def test_only_a_long_sliver_at_the_border_is_print(start: tuple[int, int], end: tuple[int, int], crossed: bool) -> None:
    page = paper(((560, -5), (420, 25)))
    cv2.line(page, start, end, (90, 30, 30), 1)
    assert ("rejected" in crossed_out(page, BLOCK)) == crossed


def test_a_line_with_a_gap_is_two_strokes() -> None:
    assert "rejected" not in crossed_out(paper(((560, -4), (540, 4)), ((536, 6), (490, 24)), thick=2), BLOCK)


def test_a_photo_that_ends_within_the_boxes_can_still_be_prepared() -> None:
    assert "disputed" not in crossed_out(paper(((660, -5), (420, 25)))[:240], BLOCK)


LINE = GOOD | {"rejected": "-", "objected": "-", "disputed": "-"}
CROSSED = {"crossed_out": {"rejected": ["disputed", "objected"]}}


def test_a_line_through_the_boxes_settles_as_no_number(place: Place, models: Models) -> None:
    version = place.ready(**CROSSED)
    models.answers = {ONE: [LINE], TWO: [LINE]}
    both_steps(version)
    assert state(version) == ("ai_agreed", NUMBERS | dict.fromkeys(("rejected", "objected", "disputed")), set()), "none, and not 0"


def test_a_dash_in_all_three_boxes_in_every_reading_is_enough(place: Place, models: Models) -> None:
    """As at Chelemei: a roof-shaped line that the picture check missed, and every reading saw only dashes."""
    version = place.ready()
    models.answers = {ONE: [LINE], TWO: [LINE]}
    both_steps(version)
    assert state(version) == ("ai_agreed", NUMBERS | dict.fromkeys(("rejected", "objected", "disputed")), set())


@pytest.mark.parametrize(("other", "prep"), [
    ({"objected": ""}, {}), ({"disputed": "0"}, {}), ({"disputed": ""}, {"crossed_out": {"rejected": ["registered", "objected"]}}),  # a lone stroke, or a shorter line
    ({"rejected": "1"}, {}), ({}, {"ink_at_border": ["rejected"]}),
    ({}, CROSSED | {"ink_at_border": ["rejected"]}),
    ({"rejected": "1"}, CROSSED), ({"objected": "1"}, CROSSED), ({"disputed": "2"}, CROSSED), ({"rejected": ""}, {})])
def test_anything_less_goes_to_people(place: Place, models: Models, other: Any, prep: Any) -> None:
    status, settled, asked = state(escalate(place, models, LINE, LINE | other, LINE, **prep))
    assert status == "needs_people" and "rejected" not in settled and asked >= {"rejected", *(f for f, x in other.items() if x)}


@pytest.mark.parametrize("other", [{"candidate_1": "57"}, {"total": "103"}, {"total": "103", "valid": "103"}])
def test_a_line_waits_as_long_as_a_number_of_its_sum_does(place: Place, models: Models, other: Any) -> None:
    status, settled, asked = state(escalate(place, models, LINE, LINE | other, LINE | other, **CROSSED))
    assert status == "needs_people" and "rejected" not in settled and "rejected" in asked


@pytest.mark.parametrize("wrong", [{"total": "103"}, {"valid": "103"}, {"candidate_1": "57"}, {"total": "", "valid": ""}])
def test_a_line_proves_nothing_when_the_votes_do_not_add_up(place: Place, models: Models, wrong: Any) -> None:
    seen = LINE | wrong
    assert "rejected" not in state(escalate(place, models, seen, seen, seen, **CROSSED))[1]


def test_a_line_seen_through_candidates_changes_nothing(place: Place, models: Models) -> None:
    """On a 2017 photo two candidates' boxes were taken for crossed out. A vote always needs an empty box or people."""
    prep = {"crossed_out": {"candidate_1": ["candidate_2"], "candidate_2": ["candidate_1"]}}
    seen = GOOD | {"candidate_2": "-", "total": "60", "valid": "60"}
    without, with_line = (state(escalate(place_, models, seen, seen, seen, **p)) for place_, p in ((place, {}), (Place(["Ann One", "Bob Two"]), prep)))
    assert with_line == without and "candidate_2" in with_line[2] and "candidate_2" not in with_line[1]


@pytest.mark.parametrize("swapped", [False, True])
def test_a_box_one_model_calls_blank_and_the_other_a_line_is_a_line(place: Place, models: Models, swapped: bool) -> None:
    version = place.ready(**CROSSED)
    models.answers = {ONE: [LINE | {"rejected": ""}], TWO: [LINE]} if swapped else {ONE: [LINE], TWO: [LINE | {"rejected": ""}]}
    first_pass.step(version, 1)
    assert state(version)[0] == "ai_agreed"
    with tx() as c:
        assert one(c, "SELECT mark FROM field_results WHERE version_id = %s AND field = 'rejected'", version)["mark"] == "dash_only"


def test_one_reading_that_could_not_read_the_box_is_enough_to_ask_people() -> None:
    form: Any = types.SimpleNamespace(fields=FIELDS, names={"candidate_1": "", "candidate_2": ""}, register=200,
                                      prep={"gate": True, "empty_boxes": []} | CROSSED)
    def seen(**other: str) -> Any:
        return {f: prompts.value(x) for f, x in (LINE | other).items()}
    readings = [Reading("a", "prepared", seen() | {"rejected": NOT_READ}), Reading("b", "prepared", seen()),
                Reading("a", "original", seen()), Reading("b", "original", seen())]
    assert weigh(form, readings[1:])[1] == set() and weigh(form, readings)[1] == {"rejected"}
    readings[0] = Reading("a", "prepared", seen(total="103"))
    assert weigh(form, readings)[1] == {"rejected"}, "one of them saw another total"


def test_the_line_is_judged_again_when_people_change_a_total(place: Place, models: Models) -> None:
    version = place.ready(**CROSSED)
    models.answers = {ONE: [LINE], TWO: [LINE]}
    first_pass.step(version, 1)
    for field in ("total", "valid"):
        ask(version, field)
        people(version, field, Value("103", 103, "written"))
    assert "rejected" in state(version)[2]
