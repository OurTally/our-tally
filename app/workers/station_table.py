"""The printed station table of a ward or constituency form, found by its ruled lines."""
import re
from itertools import pairwise
from typing import NamedTuple

import cv2
import numpy as np

from app.workers.images import Image, grey, shrink
from app.workers.ocr import near, run

ROWS = 40  # at most this many stations in one picture, and in one answer: a longer one takes minutes, and breaks off


class Table(NamedTuple):
    box: tuple[int, int, int, int]  # x0, y0, x1, y1
    rows: list[int]  # where its level lines are, from the top of the headings
    total: bool  # it ends with the totals: on a form with several pages only the last table does

    def pieces(self) -> list[list[tuple[int, int]]]:
        """The parts of the page (top, bottom) that make up each picture: the headings, and some of the rows."""
        (_, top, _, bottom), rows, edge = self.box, self.rows, (self.rows[-1] - self.rows[-2]) // 8
        first = range(1, len(rows) - 1, ROWS)
        if len(first) == 1:
            return [[(top, bottom)]]
        return [[(top, rows[1]), (rows[i] - edge, min(bottom, rows[min(i + ROWS, len(rows) - 1)] + edge))] for i in first]


def ruled(page: Image) -> tuple[Image, Image]:
    """The long level and the long upright lines."""
    g = grey(page)
    dark = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 41, 10)
    across, down = page.shape[1] // 12, page.shape[0] // 60
    level = cv2.morphologyEx(cv2.dilate(dark, np.ones((3, 1), np.uint8)), cv2.MORPH_OPEN, np.ones((1, across), np.uint8))
    upright = cv2.morphologyEx(cv2.dilate(dark, np.ones((1, 3), np.uint8)), cv2.MORPH_OPEN, np.ones((down, 1), np.uint8))
    return level, upright


def square(page: Image) -> Image:
    """A level page whose upright lines lean, as some scanners leave it: push the rows sideways until those lines stand
    straight. No turn of the page can do that. The page is returned as it is when they do not lean."""
    small = shrink(ruled(page)[1], 1600)
    lines = cv2.HoughLinesP(small, 1, np.pi / 1800, 100, minLineLength=small.shape[0] // 8, maxLineGap=8)
    if lines is None or len(lines) < 5:
        return page
    x0, y0, x1, y1 = lines.reshape(-1, 4).astype(float).T
    long = np.abs(y1 - y0) > 10 * np.abs(x1 - x0)
    lean = float(np.median((x1 - x0)[long] / (y1 - y0)[long])) if long.any() else 0.0
    h, w = page.shape[:2]
    if abs(lean) * h < 4:
        return page
    m = np.array([[1, -lean, lean * h / 2], [0, 1, 0]])
    return cv2.warpAffine(page, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def middles(share: Image, least: float, gap: int) -> list[int]:
    """The places where enough of the band is a line."""
    at = np.flatnonzero(share > least)
    return [int(g.mean()) for g in np.split(at, np.flatnonzero(np.diff(at) > gap) + 1) if len(g)]


def find_station_tables(page: Image, candidates: int) -> list[Table]:
    """Tables with a column for each candidate and for code, name, voters, total and rejected. A table without its headings
    is left out: part of it is not in the picture."""
    level, upright = ruled(page)
    lines = cv2.dilate(level | upright, np.ones((5, 5), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(lines)
    found = []
    for x, y, w, h, _ in stats[1:n]:
        if w < page.shape[1] / 3 or h < page.shape[0] / 20:
            continue
        columns = middles((upright[y: y + h, x: x + w] > 0).mean(0), 0.4, 8)
        rows = middles((level[y: y + h, x: x + w] > 0).mean(1), 0.4, 6)
        if len(columns) < candidates + 5 or len(rows) < 4:  # one of its candidates + 6 lines may be too faint
            continue
        heights = np.diff(rows)
        headed = heights[0] > 1.5 * np.median(heights)  # the names stand upright in a tall first row
        if headed:
            edge = page.shape[0] // 100
            box = max(0, x - edge), max(0, y - edge), min(page.shape[1], x + w + edge), min(page.shape[0], y + h + edge)
            last = [[page[y + top: y + bottom, x + left: x + right] for left, right in list(pairwise(columns))[:3]]
                    for top, bottom in list(pairwise(rows))[:-4:-1]]
            found.append(Table(box, [y + r for r in rows], ends_with_totals(last)))
    return found


def ends_with_totals(rows: list[list[Image]]) -> bool:
    """`rows` are the code, name and voters cells of the last rows, the last one first. The totals say TOTAL, or have voters
    but no station code while the row above has one."""
    if any(near(word, "total") for row in rows for cell in row[:2] for word in read(cell).split()):
        return True
    if len(rows) < 2:
        return False
    last, above = (len(re.sub(r"\D", "", read(row[0]))) for row in rows[:2])
    return last < 8 and above >= 12 and any(re.search(r"\d\d", read(cell)) for cell in rows[0][1:])


def read(cell: Image) -> str:
    """The print in one cell. Read by itself and large: on the whole page OCR often misses it."""
    inside = grey(cell)[4:-3, 5:-5]
    if min(inside.shape) < 10:
        return ""
    f = 60 / inside.shape[0]
    big = cv2.copyMakeBorder(cv2.resize(inside, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC), 15, 15, 15, 15,
                             cv2.BORDER_REPLICATE)
    return run(["tesseract", "-", "-", "--psm", "7"], big)
