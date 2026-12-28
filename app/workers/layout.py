"""Finding the number tables on any station form, from the printed names, labels and lines."""
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace

import cv2
import numpy as np

from app.workers.images import Image, grey
from app.workers.ocr import Word, near, words

COUNTS = ("registered", "rejected", "objected", "disputed", "valid")


@dataclass(frozen=True)
class Block:
    """One table of numbers: evenly spaced rows, a printed label on the left and a number on the right."""

    fields: tuple[str, ...]
    centers: tuple[float, ...]
    pitch: float
    label: tuple[int, int]
    number: tuple[int, int]
    text_end: int  # where the printed label ends: writing may start after it
    right: int  # where a picture of a row ends: some corrections are written beside the column


@dataclass(frozen=True)
class Layout:
    table: tuple[int, int, int, int]  # x0, y0, x1, y1
    blocks: tuple[Block, ...]


def fit_rows(points: Iterable[tuple[int, float]], tolerance: float = 0.3) -> tuple[float, float, int]:
    """Rows are evenly spaced: find first + step * row that the most rows agree on. Returns (first, step, rows found)."""
    p = np.array(sorted(set(points)), float).reshape(-1, 2)
    best = (0.0, 0.0, 0)
    for row_a, y_a in p:
        for row, y in p[p[:, 0] > row_a]:
            step = (y - y_a) / (row - row_a)
            if step < 15:
                continue
            fits = np.abs(p[:, 1] - y_a - step * (p[:, 0] - row_a)) < tolerance * step
            count = len(set(p[fits, 0]))
            if count > best[2]:
                best = (float(y_a - step * row_a), float(step), count)
    if best[2] >= 3:
        fits = np.abs(p[:, 1] - best[0] - best[1] * p[:, 0]) < tolerance * best[1]
        step, first = np.polyfit(p[fits, 0], p[fits, 1], 1)
        return float(first), float(step), best[2]
    return best


def upright_lines(page: Image, y0: float, y1: float, pitch: float, rows: float = 1.3, share: float = 0.6) -> list[int]:
    """Where printed upright lines cross most of the band y0..y1. Longer than a row, so stacked digits do not count."""
    band = grey(page)[max(0, int(y0)): int(y1)]
    dark = cv2.adaptiveThreshold(band, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 41, 10)
    whole = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((9, 3), np.uint8))  # faint lines come out broken
    tall = cv2.morphologyEx(whole, cv2.MORPH_OPEN, np.ones((int(rows * pitch), 1), np.uint8))
    xs = np.flatnonzero((cv2.dilate(tall, np.ones((1, 9), np.uint8)) > 0).mean(0) > share)
    return [int(g.mean()) for g in np.split(xs, np.flatnonzero(np.diff(xs) > 12) + 1) if len(g)]


def block(page: Image, fields: tuple[str, ...], first: float, step: float, label_x: float, text_end: float) -> Block | None:
    centers = tuple(first + step * i for i in range(len(fields)))
    top, bottom = centers[0] - step * 0.4, centers[-1] + step * 0.4
    left = next((x for x in upright_lines(page, top, bottom, step) if x > text_end), None)
    if left is None:
        return None
    # A border runs unbroken; digits stacked in a column only look like one. When the right border is cut off or faint,
    # keep everything up to the edge of the page.
    borders = upright_lines(page, top, bottom, step, 2.3, 0.8)
    right = next((x for x in borders if x > left + 2 * step), page.shape[1])
    end = right + 2 * step
    if fields == COUNTS:  # another table starts beside it, with printed numbers of its own
        end = next((x for x in borders if right + 0.2 * step < x < end), right + 0.35 * step)
    return Block(fields, centers, step, (max(0, int(label_x)), left), (left, right), left,
                 min(page.shape[1], int(end)))


def ends_at(word: Word, words: list[Word], step: float) -> float:
    """Where the print that a word belongs to ends: the next words count as long as they stand close."""
    end = word.x + word.w
    for w in sorted((w for w in words if abs(w.y - word.y) < 0.3 * step), key=lambda w: w.x):
        if end <= w.x + w.w and w.x - end < 0.6 * step and re.search("[A-Za-z]{2}", w.text):
            end = w.x + w.w
    return end


def find_tables(page: Image, found: list[Word], names: dict[str, str]) -> Layout | None:
    """Find the tables from the candidates' printed names ({field: name}, in ballot order) and the labels of the counts."""
    n = len(names)
    tokens = [(i, t) for i, name in enumerate(names.values()) for t in re.findall(r"[a-z]{3,}", name.lower())]
    left = [w for w in found if w.x < page.shape[1] * 0.6]
    votes = [(i, w) for w in left for i, t in tokens if near(w.text, t)] + [(n, w) for w in left if near(w.text, "total")]
    first, step, rows = fit_rows((i, w.y) for i, w in votes)
    if rows < max(2, round(0.7 * (n + 1))):
        return None
    on_row = [w for i, w in votes if abs(w.y - first - step * i) < 0.3 * step]
    end = first + step * (n + 0.6)
    labels = {"registered": 0, "rejected": 1, "rejection": 2, "objected": 2, "disputed": 3, "cast": 4}
    y0, y1, half = int(end), int(end + 12 * step), int(page.shape[1] * 0.6)
    closer = [replace(w, y=w.y + y0) for w in words(page[y0:y1, :half])]  # small print: look again, larger
    counts = [(i, w) for w in (*left, *closer) for t, i in labels.items() if end < w.y < y1 and near(w.text, t)]
    c_first, c_step, c_rows = fit_rows((i, w.y) for i, w in counts)
    if c_rows < 3 or not 0.4 * step < c_step < 2 * step:
        return None
    c_row = [w for i, w in counts if abs(w.y - c_first - c_step * i) < 0.3 * c_step]
    label_x = min(w.x for w in on_row) - 1.5 * step
    ends = [w.x + w.w for w in on_row]
    a = block(page, (*names, "total"), first, step, label_x, float(np.percentile(ends, 90)))
    # Not the furthest end: a word read together with the pen line beside it seems to end past the box.
    b = block(page, COUNTS, c_first, c_step, label_x, float(np.median([w.x + w.w for w in c_row])))
    if a is None or b is None:
        return None
    a = replace(a, text_end=min(a.number[0], int(max(ends_at(w, left, step) for w in on_row) + 0.2 * step)))
    return Layout((max(0, int(label_x - step)), max(0, int(first - 2.5 * step)), page.shape[1],
                   min(page.shape[0], int(c_first + c_step * 6))), (a, b))
