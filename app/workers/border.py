"""Is there pen ink on or beside the right border of a number box? A 1 written there looks like the border, to people and to
AI, and a lost 1 is a wrong number. Measured on 144 scans of one by-election."""
import cv2
import numpy as np

from app.workers.images import Image, clean, grey
from app.workers.ink import PITCH, dark_parts, without_lines
from app.workers.layout import Block


def ink_at_border(page: Image, b: Block) -> list[str]:
    """The rows where the border is wider than usual over its height, or has an upright stroke beside it."""
    f, half = PITCH / b.pitch, int(0.45 * b.pitch)
    top = max(0, int(b.centers[0] - b.pitch))
    strip = clean(page, 0.85)[top: int(b.centers[-1] + b.pitch), max(0, b.number[1] - half): b.number[1] + half]
    dark = dark_parts(cv2.resize(strip, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)) > 0
    middle = _line(dark)
    if middle is None:
        return list(b.fields)  # the border was not found, so nothing is known about it
    widths = np.array([_width(row, round(x)) for row, x in zip(dark, middle, strict=True)])
    usual = float(np.median(widths[widths > 0])) if widths.any() else 0
    away = np.abs(np.arange(dark.shape[1]) - middle[:, None])
    beside = cv2.dilate(dark.astype(np.uint8), np.ones((1, 3), np.uint8)) * ((away > usual / 2 + 2) & (away < 0.3 * PITCH))
    found = []
    for field, c in zip(b.fields, b.centers, strict=True):
        y = (c - top) * f
        wide = widths[int(y - 0.45 * PITCH): int(y + 0.45 * PITCH)] > 1.5 * usual
        if wide.mean() > 0.8 or _longest(beside[max(0, int(y - 0.5 * PITCH)): int(y + 0.5 * PITCH)]) >= 0.78 * PITCH:
            found.append(field)
    return found


def cut_off(page: Image, b: Block) -> bool:
    """Does the scan end inside the number column? Then its right border is gone, and digits run into the end of the paper.
    A digit that is gone altogether leaves nothing to see, so this is about the whole column, never about one row.
    Limits set on 332 scans of two by-elections, 22 of them without a border: all 10 with cut digits are found, and 1 that is whole."""
    if b.number[1] < page.shape[1]:  # the border was found
        return False
    f, top = PITCH / b.pitch, max(0, int(b.centers[0] - b.pitch))
    band = page[top: int(b.centers[-1] + b.pitch), b.number[0]:]
    paper = cv2.resize(grey(band), None, fx=f, fy=f, interpolation=cv2.INTER_AREA) < 244
    pen = cv2.resize(clean(page, 0.85)[top: int(b.centers[-1] + b.pitch), b.number[0]:], None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
    ink, touching = without_lines(dark_parts(pen)) > 0, []
    for c in b.centers:
        y = int((c - top) * f)
        row = slice(max(0, y - int(0.38 * PITCH)), y + int(0.38 * PITCH))
        filled = np.flatnonzero(paper[row].mean(0) > 0.12)
        if len(filled):
            end = int(filled[-1]) + 1
            touching.append(int(ink[row, max(0, end - 10): end].any(1).sum()))
    # As tall as the row is the border itself, right at the end of the paper.
    return sum(12 < n <= 45 for n in touching) >= 3 and sum(n >= 62 for n in touching) <= 1


def _line(dark: Image) -> Image | None:
    """Where the border is on each pixel row: the straight line through the long upright ones."""
    upright = cv2.dilate(dark.astype(np.uint8), np.ones((1, 3), np.uint8))
    y, x = np.nonzero(cv2.morphologyEx(upright, cv2.MORPH_OPEN, np.ones((int(1.6 * PITCH), 1), np.uint8)))
    fit = np.zeros(2)
    for _ in range(4):
        if len(y) < 50:
            return None
        fit = np.polyfit(y, x, 1)
        near = np.abs(x - (fit[0] * y + fit[1])) < 4
        y, x = y[near], x[near]
    return fit[0] * np.arange(len(dark)) + fit[1]


def _width(row: Image, x: int) -> int:
    """How many dark pixels lie side by side at the border."""
    near = [i for i in range(max(0, x - 3), min(len(row), x + 4)) if row[i]]
    if not near:
        return 0
    start = min(near, key=lambda i: abs(i - x))
    light = np.flatnonzero(~row)
    left, right = light[light < start], light[light > start]
    return int((right[0] if len(right) else len(row)) - (left[-1] if len(left) else -1) - 1)


def _longest(marks: Image) -> int:
    """The tallest unbroken upright run of dark pixels."""
    best, run = 0, np.zeros(marks.shape[1], int)
    for row in marks:
        run = (run + 1) * row
        best = max(best, int(run.max(initial=0)))
    return best
