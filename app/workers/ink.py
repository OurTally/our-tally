"""Is there handwriting in each number box? Catches a model filling in a blank box. Also finds where it is."""
from dataclasses import dataclass

import cv2
import numpy as np

from app.workers.images import Image, clean
from app.workers.layout import COUNTS, Block

PITCH = 93.6  # rows are scaled to this height, the one the limits below were measured at
LOW = 90  # fewer pen pixels than this means an empty box
Mark = tuple[int, int, int, int]  # x, y, width, height
Span = tuple[int, int, int]  # from x, to x, height


def dark_parts(g: Image) -> Image:
    return cv2.adaptiveThreshold(cv2.GaussianBlur(g, (5, 5), 0), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 61, 9)


def pen_marks(dark: Image) -> Image:
    """Upright pen strokes: digits have them; printed lines and the long dashes that block tampering do not."""
    strokes = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((17, 2), np.uint8))
    lines = cv2.morphologyEx(strokes, cv2.MORPH_OPEN, np.ones((int(1.6 * PITCH), 1), np.uint8))
    strokes[cv2.dilate(lines, np.ones((1, 7), np.uint8)) > 0] = 0  # table borders, even where a digit touches them
    n, label, stats, _ = cv2.connectedComponentsWithStats(strokes)
    tall = [i for i in range(1, n) if stats[i][3] > 2 * PITCH]  # pen lines crossing several rows
    return (strokes > 0) & ~np.isin(label, tall)


def without_lines(dark: Image) -> Image:
    dark = dark.copy()
    for line in ((1, int(PITCH)), (int(1.3 * PITCH), 1)):  # long dashes and table borders
        found = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones(line, np.uint8))
        dark[cv2.dilate(found, np.ones((3, 3), np.uint8)) > 0] = 0
    return dark


def tall_pieces(dark: Image) -> list[Mark]:
    """Pieces of ink of about a digit's size. Finds digits without an upright stroke, which `pen_marks` cannot. A narrow
    piece, or one as tall as the row, may be part of a slanting border, so it does not count here."""
    return [(x, y, w, h) for x, y, w, h, area in cv2.connectedComponentsWithStats(without_lines(dark))[2][1:]
            if 0.3 * PITCH < h < 0.9 * PITCH and 0.2 * PITCH < w < 1.5 * PITCH and area > 100]


@dataclass(frozen=True)
class Ink:
    amounts: dict[str, int]  # pen pixels in each box
    shift: float  # how far below its printed row the writing sits (page pixels)
    empty: list[str]
    left: bool  # most of the writing is left of the column


def look(page: Image, b: Block) -> Ink:
    """What is written in each row, from the end of the printed label on: some officers write left of the column."""
    f = PITCH / b.pitch
    top = max(0, int(b.centers[0] - 1.5 * b.pitch))
    g = clean(page, 0.85)[top: int(b.centers[-1] + 2 * b.pitch), b.text_end: b.right]
    g = cv2.resize(g, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
    dark = dark_parts(g)
    strokes, pieces = pen_marks(dark), tall_pieces(dark)
    border, end = (int((x - b.text_end) * f) for x in b.number)
    strokes[:, max(0, border - 14): border + 14] = False
    strokes[:, end - 6:] = False  # what is written beside the box says nothing about the box
    left = bool(strokes[:, :border].sum() > strokes[:, border:].sum())
    rows = strokes.sum(1).astype(int)
    total = np.concatenate([[0], np.cumsum(rows)])

    def span(center: float, half: float, shift: int) -> tuple[int, int]:
        a, z = (int(np.clip((center - top) * f + shift + side, 0, len(rows))) for side in (-half, half))
        return a, z

    def ink(center: float, half: float, shift: int) -> int:
        a, z = span(center, half, shift)
        return int(total[z] - total[a])

    def fit(shift: int, between: float = 0) -> float:
        return sum(min(ink(c, PITCH * 0.3, shift), 900) - between * ink(c + b.pitch / 2, PITCH * 0.1, shift)
                   for c in b.centers) - abs(shift) * 6

    shifts = range(-25, 56, 5)  # writing often sits a little low
    shift = max(shifts, key=lambda s: (fit(s), s))
    if shift > 0.3 * PITCH:  # half a row: true, or are two halves of different numbers taken for one?
        shift = max(shifts, key=lambda s: (fit(s, 1), s))
    amounts = {field: ink(c, PITCH * 0.36, shift) for field, c in zip(b.fields, b.centers, strict=True)}
    empty = []
    for field, c in zip(b.fields, b.centers, strict=True):
        above, below = span(c, PITCH * 0.36, shift)
        digits = [m for m in pieces if above <= m[1] + m[3] / 2 < below]
        if amounts[field] < LOW and not any(border + 14 < x + w / 2 < end - 6 or x + w / 2 < border - 14 for x, _, w, _ in digits):
            empty.append(field)
    return Ink(amounts, shift / f, empty, left)


def pieces(cleaned: Image, b: Block, center: float) -> tuple[list[Span], int]:
    """The writing of a row, as (from x, to x, height) on the page, and how much ink there is on the edges of the row."""
    f = PITCH / b.pitch
    row = cleaned[max(0, int(center - 0.6 * b.pitch)): int(center + 0.6 * b.pitch), b.label[0]: b.right]
    dark = dark_parts(cv2.resize(row, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC))
    left, right = ((x - b.label[0]) * f for x in b.number)
    edge, band = int(0.15 * PITCH), int(0.2 * PITCH)
    whole = without_lines(dark)[:, int(left):] > 0
    beside_rows = int(whole[:band].any(0).sum() + whole[-band:].any(0).sum())
    print_end = left - 0.25 * PITCH if b.fields == COUNTS else (b.text_end - b.label[0]) * f
    out = []
    for x, _, w, h, area in cv2.connectedComponentsWithStats(without_lines(dark[edge:-edge]))[2][1:]:
        middle, end = x + w / 2, x + w
        if h < 0.33 * PITCH or area < 110 or w < 0.06 * PITCH or (h > 0.75 * PITCH and w < 0.2 * PITCH) or end <= print_end:
            continue
        if x - 0.05 * PITCH < left < end + 0.05 * PITCH and w < 0.7 * PITCH and area < 600:  # a pen line starts on the border
            continue
        if (abs(middle - left) < 0.4 * PITCH and w < 0.35 * PITCH and area < 600) or (
                abs(middle - right) < 0.25 * PITCH and w < 0.12 * PITCH):  # what is left of a border
            continue
        if x > right + 0.2 * PITCH and (end > dark.shape[1] - 0.12 * PITCH or h > 0.85 * PITCH):  # the edge of the paper
            continue
        out.append((int(b.label[0] + x / f), int(b.label[0] + end / f), int(h)))
    return out, beside_rows


def around_number(page: Image, b: Block, center: float, text_end: int | None) -> tuple[int, int] | None:
    """From where to where the number stands. `text_end`: the officer wrote left of the column, somewhere after this."""
    start, end = b.label[0], b.right
    f = PITCH / b.pitch
    row = clean(page, 0.85)[max(0, int(center - 0.45 * b.pitch)): int(center + 0.45 * b.pitch), start:end]
    dark = dark_parts(cv2.resize(row, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC))
    stats = cv2.connectedComponentsWithStats(pen_marks(dark).astype(np.uint8))[2][1:]
    faint = sorted((int(s[0]), int(s[0] + s[2]), int(s[3])) for s in stats if s[3] > 0.18 * PITCH)
    marks = sorted([(int(s[0]), int(s[0] + s[2]), int(s[3])) for s in stats if s[3] > 0.3 * PITCH]
                   + [(x, x + w, h) for x, _, w, h in tall_pieces(dark) if h < 0.75 * PITCH])  # taller: a line across the box
    box, box_end = (b.number[0] - start) * f + 14, (b.number[1] - start) * f
    marks = [m for m in marks if m[2] < 0.85 * PITCH or m[1] - m[0] > 0.2 * PITCH
             or min(abs(m[0] - box), abs(m[0] - box_end)) > PITCH]  # a slanting border of the box
    found = [m for m in marks if box < m[0] < box_end - 6]  # beyond the box is the next column, with printed numbers
    inside = bool(found)
    if not found and text_end is not None:
        found = [m for m in marks if (text_end - start) * f < m[0] <= box]
    border = 0.2 * PITCH  # wider than a border line
    if not found:  # written just before the box. Anything further left is the printed name
        found = [m for m in marks if box - 1.2 * PITCH < m[1] and m[0] <= box and (
            m[1] - m[0] > border or abs(m[1] - box + 14) > border)][-1:]
    if not found:  # written on the right border
        found = [m for m in marks if box_end - 6 <= m[0] < box_end + 0.35 * PITCH and m[1] - m[0] > border]
    if not found and box_end - box > 8 * PITCH:  # small or faint digits would be lost in a picture of such a wide box
        found = faint_number([m for m in faint if box < m[0] < box_end - 6])
    if not found or (box_end - box < 8 * PITCH and all(m[2] > 0.8 * PITCH for m in found)):  # nothing, or one line across
        return None
    found = without_line_ends(found, dark)
    print_end = box - 1.2 * PITCH if inside or b.text_end >= b.number[0] else (b.text_end - start) * f
    first, last = found[0][0], max(m[1] for m in found)
    for near in reversed(faint):  # weak strokes beside the number, and a number that starts left of the box
        if print_end < near[0] < first and first - near[1] < 1.3 * PITCH:
            first = near[0]
    for near in faint:
        if near[1] > last and near[0] - last < (0.35 if inside and near[0] > box_end else 0.9) * PITCH:
            last = near[1]
    beside = [m for m in marks if m[0] > box_end + 0.1 * PITCH]  # a corrected number written right of the box
    if inside and len(beside) > 2 and beside[0][0] - max(last, box_end) < PITCH:
        last = max(m[1] for m in beside)
    left, right = first - 1.6 * PITCH, last + 1.5 * PITCH  # wide enough for one digit that was not detected
    if inside and box_end - last < 3 * PITCH:  # up to the border of the box, or past it when the writing crosses it
        right = max(box_end + 0.4 * PITCH, last + 0.5 * PITCH if last > box_end - 0.1 * PITCH else 0)
    return max(start, int(start + left / f)), min(end, int(start + right / f))


def without_line_ends(marks: list[Span], dark: Image) -> list[Span]:
    """Officers draw a long line in front of a number. The blot or arrow head at its far end is as tall as a digit, but it
    is not part of the number. So of marks that stand far apart, only those with enough ink count."""
    line = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, int(PITCH)), np.uint8)).any(0)
    groups = [[marks[0]]]
    for m in marks[1:]:
        last = max(x[1] for x in groups[-1])
        if m[0] - last > 1.5 * PITCH and line[last: m[0]].mean() > 0.5:
            groups.append([m])
        else:
            groups[-1].append(m)
    ink = [sum(m[2] for m in g) for g in groups]
    kept = [g for g, amount in zip(groups, ink, strict=True) if amount >= 0.5 * max(ink)]
    if max(m[1] for m in kept[-1]) - kept[0][0][0] > 6 * PITCH:  # the line comes first, then the number
        kept = kept[-1:]
    return [m for g in kept for m in g]


def faint_number(marks: list[Span]) -> list[Span]:
    """The weak strokes that stand together and have the most ink, if that is enough for a digit."""
    groups: list[list[Span]] = []
    for m in marks:
        if groups and m[0] - groups[-1][-1][1] < 1.5 * PITCH:
            groups[-1].append(m)
        else:
            groups.append([m])
    best = max(groups, key=lambda g: sum(m[2] for m in g), default=[])
    return best if sum(m[2] for m in best) > 0.4 * PITCH else []
