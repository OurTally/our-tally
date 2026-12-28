"""A pen line drawn through several empty boxes at once. In one box it could be a 1; it is not when it runs on through the
whole of the next box. Anything else in the box, however thin, and the box does not count as crossed out.
Writing paler than the paper's watermark is not seen here: there we rely on every model seeing no number."""
import cv2
import numpy as np

from app.workers.images import Image, clean
from app.workers.ink import PITCH, dark_parts
from app.workers.layout import Block

STRAY = int(0.12 * PITCH)  # how far a drawn line may be from a straight one


def crossed_out(page: Image, b: Block) -> dict[str, list[str]]:
    """The boxes with nothing but such lines in them, each with the neighbours that a line runs through as well."""
    f = PITCH / b.pitch
    top, left = max(0, int(b.centers[0] - b.pitch)), b.number[0]
    area = clean(page, 0.85)[top: int(b.centers[-1] + b.pitch), left: b.number[1]]
    dark = dark_parts(cv2.resize(area, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC))
    print_ = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, int(1.6 * PITCH)), np.uint8))
    print_ = cv2.bitwise_or(print_, cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((int(1.6 * PITCH), 1), np.uint8)))
    print_ = cv2.dilate(print_, np.ones((3, 3), np.uint8))
    pen = cv2.subtract(dark, print_)
    middles = [(c - top) * f for c in b.centers]
    segments = cv2.HoughLinesP(pen, 1, np.pi / 360, 40, minLineLength=int(1.7 * PITCH), maxLineGap=int(0.25 * PITCH))
    through: dict[str, set[str]] = {field: set() for field in b.fields}
    slants: dict[str, set[bool]] = {field: set() for field in b.fields}
    rest = pen.copy()
    for x0, y0, x1, y1 in (segments.reshape(-1, 4) if segments is not None else ()):
        low, high = sorted((y0, y1))
        crossed = [field for field, y in zip(b.fields, middles, strict=True) if low < y - 0.35 * PITCH and high > y + 0.4 * PITCH]
        if len(crossed) > 1 and _out_at_side(x0 if y0 == high else x1, pen.shape[1]):
            crossed += [field for field, y in zip(b.fields, middles, strict=True)
                        if field not in crossed and low < y - 0.35 * PITCH and high > y + 0.25 * PITCH]
        inner = [(int(y - 0.35 * PITCH), int(y + 0.35 * PITCH)) for field, y in zip(b.fields, middles, strict=True) if field in crossed]
        if len(crossed) > 1 and _take_out(rest, pen, print_, (x0, y0), (x1, y1), inner):
            for field in crossed:
                through[field] |= {*crossed} - {field}
                slants[field].add(bool((x1 > x0) == (y1 > y0)))
    out = {}
    taken = cv2.subtract(pen, rest)
    for field, y in zip(b.fields, middles, strict=True):
        if not through[field] or len(_runs(taken[int(y)])) > len(slants[field]):  # two lines meet in a roof; side by side they may be an 11
            continue
        first = max(0, int(y - 0.45 * PITCH))
        _, _, pieces, _ = cv2.connectedComponentsWithStats(rest[first: int(y + 0.45 * PITCH)])
        if not any(_written(int(x), int(first + at - y), int(w), int(h), rest.shape[1]) for x, at, w, h, _ in pieces[1:]):
            out[field] = sorted(through[field])
    return out


def _out_at_side(x: int, width: int) -> bool:
    """Whether the lower end of a line is at the side of the boxes. There it may leave the last one before its lower border."""
    return not 0.1 * PITCH < x < width - 0.1 * PITCH


def _written(x: int, y: int, w: int, h: int, width: int) -> bool:
    """Not a speck, and not what is left of a printed line: flat and next to the border, or on the edge itself.
    `y` is from the middle of the row."""
    sliver = h <= 3 and ((w < 0.35 * PITCH and abs(y) > 0.41 * PITCH) or (w > 0.9 * PITCH and abs(y) > 0.35 * PITCH))  # no digit is so wide
    printed = sliver or x + w <= 0.05 * PITCH or x >= width - 0.05 * PITCH
    return max(w, h) > 0.07 * PITCH and not printed


def _take_out(rest: Image, pen: Image, print_: Image, start: tuple[int, int], end: tuple[int, int],
              inner: list[tuple[int, int]]) -> bool:
    """Take one line out of `rest`, only as wide as the pen drew it. False: it is not one line. There is a gap in it that no
    printed line explains, it jumps aside, or something touches it in the middle of a box (`inner`)."""
    (y0, x0), (y1, x1) = sorted(((int(start[1]), int(start[0])), (int(end[1]), int(end[0]))))
    runs, out, gap = [], [], 0
    for y in range(y0, y1 + 1):
        x = x0 + (x1 - x0) * (y - y0) / max(1, y1 - y0)
        near = [(a, e) for a, e in _runs(pen[y]) if a - STRAY <= x <= e + STRAY]
        gap = 0 if near else gap + (not print_[y, int(x)])
        if gap > 1:
            return False
        if near:
            runs.append((y, *min(near, key=lambda r: abs((r[0] + r[1]) / 2 - x))))
    usual = float(np.median([e - a for _, a, e in runs])) if runs else 0
    off, last = 0.0, None  # how far the hand is from the straight line
    for y, a, e in runs:
        x = x0 + (x1 - x0) * (y - y0) / max(1, y1 - y0)
        if e - a <= 1.3 * usual + 1:
            off = (a + e) / 2 - x
            if last is not None and abs(off - last) > usual / 2 + 1:
                return False  # it goes on beside itself: two strokes
            last = off
        elif any(top < y < bottom for top, bottom in inner):
            return False
        else:  # the two sides of a roof meet: only the line's own part goes
            a, e = max(a, int(x + off - usual / 2 - 2)), min(e, int(x + off + usual / 2 + 3))
        out.append((y, a, e))
    for y, a, e in out:
        rest[y, a:e] = 0
    return bool(runs)


def _runs(row: Image) -> list[tuple[int, int]]:
    """Where the ink starts and ends along one row of the picture."""
    edges = np.flatnonzero(np.diff(np.concatenate(([0], (row > 0).astype(np.int8), [0]))))
    return [(int(a), int(e)) for a, e in edges.reshape(-1, 2)]
