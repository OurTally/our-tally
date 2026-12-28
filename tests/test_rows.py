"""Cutting rows, and finding the ink in them. Drawn pages."""
import cv2
import numpy as np
from row_kit import drawn, write

from app.workers import cuts, ink, layout
from app.workers.ocr import Word


def test_rows_are_found_among_misread_words() -> None:
    points = [(i, 100 + 40 * i + (i % 3)) for i in range(10) if i != 4] + [(2, 900.0), (7, 130.0)]
    first, step, n = layout.fit_rows(points)
    assert abs(first - 101) < 3 and abs(step - 40) < 1 and n == 9


def test_the_ink_check_sees_digits_but_not_dashes() -> None:
    page, block = drawn()
    write(page, "045", 700, 225)
    cv2.line(page, (320, 294), (840, 297), (60, 30, 30), 5)
    assert ink.look(page, block).empty == ["b", "c"]


def test_the_ink_check_sees_digits_without_an_upright_stroke() -> None:
    page, block = drawn()
    cv2.polylines(page, [np.array([[760, 180], [775, 168], [792, 180], [785, 195], [758, 222], [796, 220]])], False, (60, 30, 30), 5)
    assert ink.look(page, block).empty == ["b", "c"]


def test_numbers_written_left_of_the_column_are_seen_and_shown() -> None:
    page, block = drawn(text_end=60)
    for i, y in enumerate((225, 319, 413)):
        write(page, f"{i + 1}45", 120, y)
    seen = ink.look(page, block)
    assert seen.empty == [] and seen.left
    for pictures in (cuts.close_ups(page, block, seen.shift), cuts.one_number(page, block, seen)):
        assert all((p[20:-20, 100: 250] < 120).any() for p in pictures.values())


def test_a_close_up_is_never_cut_to_the_digits() -> None:
    page, block = drawn()
    write(page, "045", 700, 225)
    seen = ink.look(page, block)
    assert {p.shape[1] for p in cuts.close_ups(page, block, seen.shift).values()} == {1000}


def test_people_see_only_the_number_and_all_of_it() -> None:
    page, block = drawn()
    write(page, "8", 700, 225)
    write(page, "31045", 520, 319)
    write(page, "7", 700, 413)
    write(page, "9", 890, 413)  # a correction beside the box
    small = cuts.one_number(page, block, ink.look(page, block))
    assert small["a"].shape[1] < 400  # not the label
    whole = (page[250:340, 500:855] < 120).sum()
    assert (small["b"] < 120).sum() >= whole and (small["c"][:, -120:] < 120).any()


def test_an_empty_box_is_shown_alone_between_its_printed_lines() -> None:
    page, block = drawn()
    for y in (153, 247, 341, 435):
        cv2.line(page, (0, y), (860, y), (0, 0, 0), 3)
    write(page, "NAME", 40, 319)
    for y in (238, 430):  # the rows above and below, close to the lines
        write(page, "000", 700, y)
    cv2.line(page, (310, 300), (850, 290), (60, 30, 30), 5)  # a dash
    assert ink.around_number(page, block, 294, None) is None
    box = cuts.one_number(page, block, ink.look(page, block))["b"]
    assert box.shape[1] < 640 and 94 < box.shape[0] < 130  # no name, a small edge
    dark = (box[:, 40:-60] < 120).all(2).any(1)
    assert dark[12:-12].any() and not dark[:7].any() and not dark[-7:].any()  # no digits of other rows


def test_a_very_wide_empty_box_is_not_shrunk_to_a_thread() -> None:
    page = np.full((900, 2600, 3), 235, np.uint8)
    block = layout.Block(("a", "b", "c"), (300, 347, 394), 47, (0, 1300), (1300, 2430), 700, 2480)
    shapes = [p.shape for p in cuts.one_number(page, block, ink.look(page, block)).values()]
    assert all(w > 1130 and w / h < 5.2 for h, w, _ in shapes)


def test_the_blot_where_a_long_line_starts_is_not_part_of_the_number() -> None:
    page = np.full((700, 2600, 3), 235, np.uint8)
    block = layout.Block(("a", "b", "c"), (200, 294, 388), 94, (0, 300), (300, 2400), 230, 2500)
    for x, y in ((2230, 225), (2230, 319), (2230, 413)):
        write(page, "001", x, y)
    cv2.line(page, (370, 294), (2170, 297), (60, 30, 30), 5)
    cv2.circle(page, (370, 294), 20, (60, 30, 30), -1)
    cv2.line(page, (370, 388), (2235, 392), (60, 30, 30), 5)  # this one runs into the number
    cv2.circle(page, (370, 388), 20, (60, 30, 30), -1)
    for c in (294, 388):
        left, right = ink.around_number(page, block, c, None) or (0, 0)
        assert 2000 < left < 2225 and right > 2345


def test_a_number_and_its_correction_far_apart_are_both_shown() -> None:
    page, block = drawn()
    write(page, "142", 330, 319)
    write(page, "000", 730, 319)
    left, right = ink.around_number(page, block, 294, None) or (0, 0)
    assert left < 330 and right > 845


def test_small_slanting_digits_without_upright_strokes_are_found() -> None:
    page, block = drawn()
    for x in (720, 765, 810):
        cv2.ellipse(page, (x, 294), (13, 24), 40, 0, 360, (60, 30, 30), 3)
    left, right = ink.around_number(page, block, 294, None) or (0, 0)
    assert 500 < left < 700 and right > 835


def test_a_crossed_out_box_is_shown_whole_without_the_print_beside_it() -> None:
    page, block = drawn()
    cv2.line(page, (310, 100), (855, 500), (60, 30, 30), 5)
    write(page, "1.", 910, 319)  # the number of the next table's row
    assert ink.around_number(page, block, 294, None) is None
    assert cuts.empty_box(page, block, 294, None).shape[1] < 640


def test_a_long_first_digit_and_a_last_one_without_an_upright_stroke_are_not_cut_off() -> None:
    page, block = drawn()
    cv2.line(page, (640, 60), (640, 250), (60, 30, 30), 5)  # a 1 that runs through the rows above
    write(page, "45", 680, 225)
    left, _ = ink.around_number(page, block, 200, None) or (0, 0)
    assert left < 630
    page, block = drawn(text_end=60)
    for y in (225, 319, 413):
        write(page, "21", 90, y)
        cv2.polylines(page, [np.array([[190, y - 45], [205, y - 57], [222, y - 45], [215, y - 30], [188, y - 3], [226, y - 5]])],
                      False, (60, 30, 30), 5)
    seen = ink.look(page, block)
    assert seen.left
    for c in block.centers:
        left, right = ink.around_number(page, block, c + max(0, seen.shift), block.text_end) or (0, 0)
        assert left < 88 and right > 230


def test_rows_around_the_asked_number_are_paler_but_never_erased() -> None:
    page, block = drawn()
    for text, y in (("111", 232), ("888", 326), ("111", 420)):
        write(page, text, 640, y, 3, 7)
    after = cuts.one_number(page, block, ink.look(page, block))["b"]
    middle = after[:, 60:-60]
    assert not (middle[:12] < 120).any() and not (middle[-12:] < 120).any()
    assert (middle[:12] < 170).any() and (middle[-12:] < 170).any()  # still there to see
    assert (after < 120).sum() > 0.9 * (page[256:332, 600:855] < 120).sum()  # the wanted number is whole


def test_the_picture_of_a_count_stops_before_the_next_table() -> None:
    page = np.full((900, 1600, 3), 235, np.uint8)
    for x in (600, 800, 830):
        cv2.line(page, (x, 80), (x, 620), (0, 0, 0), 3)
    found = layout.block(page, layout.COUNTS, 150, 90, 20, 500)
    assert found and found.number == (600, 800) and 800 < found.right <= 832


def test_a_slanting_border_is_not_a_number() -> None:
    page = np.full((700, 2600, 3), 235, np.uint8)
    block = layout.Block(("a", "b", "c"), (200, 294, 388), 94, (0, 300), (300, 2400), 230, 2500)
    cv2.line(page, (304, 250), (314, 335), (60, 30, 30), 6)
    assert ink.around_number(page, block, 294, None) is None


def test_a_last_digit_that_crosses_the_right_border_is_not_cut() -> None:
    page = np.full((700, 2600, 3), 235, np.uint8)
    block = layout.Block(("a", "b", "c"), (200, 294, 388), 94, (0, 300), (300, 2400), 230, 2500)
    for x in (2230, 2310, 2390):  # the border was measured at 2400, but is further right in this row
        cv2.ellipse(page, (x, 294), (34, 34), 0, 0, 360, (60, 30, 30), 4)
    right = (ink.around_number(page, block, 294, None) or (0, 0))[1]
    assert right > 2430


def test_a_correction_written_right_of_the_box_is_shown() -> None:
    page = np.full((700, 2600, 3), 235, np.uint8)
    block = layout.Block(("a", "b", "c"), (200, 294, 388), 94, (0, 300), (300, 2200), 230, 2500)
    write(page, "413", 2070, 319)
    write(page, "409", 2240, 319)
    right = (ink.around_number(page, block, 294, None) or (0, 0))[1]
    assert right > 2355


def test_a_label_read_together_with_the_pen_line_does_not_move_the_box() -> None:
    page = np.full((1600, 1600, 3), 235, np.uint8)
    names = {f"candidate_{i}": n for i, n in enumerate(("Alpha", "Bravo", "Charlie", "Delta"))}
    words = [Word(n, 100, 200 + 60 * i, 80, 30) for i, n in enumerate((*names.values(), "Total"))]
    words += [Word(n, 100, 620 + 60 * i, 80, 30) for i, n in enumerate(("Registered", "Rejected", "Objected", "Disputed", "Cast"))]
    words.append(Word("Rejected", 100, 680, 502, 30))  # one long word, up to the far side of the border
    for x, top, bottom in ((600, 160, 890), (900, 160, 890), (930, 580, 890)):
        cv2.line(page, (x, top), (x, bottom), (0, 0, 0), 3)
    found = layout.find_tables(page, words, names)
    assert found and found.blocks[1].number == (600, 900)
