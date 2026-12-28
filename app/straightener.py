"""Straighten a scan or a phone photo of a printed form, for app/rescue.py. It never refuses a picture and never crops one.

All ways give one matrix, so the picture is warped only once. The first that works is used:
  corners    the 4 corners of the page, when they are all in the picture
  lines      the vanishing points of the ruled lines, when a corner is cut off or the corners do not make the lines level
  rotation   the typical tilt of the ruled lines
  unchanged  nothing could be measured"""
import math
from dataclasses import dataclass, replace
from typing import Any

import cv2
import numpy as np

from app.sheet import Image, Lines, find_sheet, ruled_lines

LEVEL = 0.2  # degrees of tilt that may stay
ENOUGH = 6  # lines that must agree


@dataclass(frozen=True)
class Straight:
    page: Image  # in colour; what the warp added is white
    sheet: Image  # 255 where the paper is
    method: str
    before: float | None  # degrees, None when it could not be measured
    after: float | None
    cut_off: bool  # lines of the form run into the edge of the picture


def straighten(image: Image) -> Straight:
    h, w = image.shape[:2]
    whole = np.full((h, w), 255, np.uint8)
    corners, sheet = find_sheet(image)
    lines = ruled_lines(image, sheet)
    if tilt(lines) is None and corners is None:  # uneven light can hide half of the page
        sheet, lines = whole, ruled_lines(image, whole)
    before = tilt(lines)
    best = Straight(image, sheet, "unchanged", before, before, _runs_off(lines, w, h))
    matrix = np.eye(3)
    for _ in range(2):  # the second time corrects what is left: lines are found better on a straighter page
        method, more, hoped = _way(lines, corners, *best.page.shape[1::-1])
        if method == "unchanged":
            break
        matrix, size = _canvas(more @ matrix, w, h)
        page = cv2.warpPerspective(image, matrix, size, flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))
        moved = cv2.warpPerspective(sheet, matrix, size, flags=cv2.INTER_NEAREST)
        lines, corners = ruled_lines(page, moved), None
        left = tilt(lines)
        if best.after is not None and (hoped if left is None else left) >= best.after:
            break
        best = replace(best, page=page, sheet=moved, method=method if best.method in ("unchanged", method) else f"{best.method}+{method}", after=left)
        if left is None or left <= LEVEL:
            break
    return best


def _way(lines: Lines, corners: Any, w: int, h: int) -> tuple[str, Any, float]:
    """The first way that makes the lines level, or the one that comes closest, and the tilt it should leave."""
    ways: list[tuple[str, Any]] = []
    now = tilt(lines)
    if now is None or now > LEVEL:  # nearly level already: a small turn at most
        ways = [("corners", _from_corners(corners)), ("lines", _from_lines(lines, w, h))]
    best, least = ("unchanged", np.eye(3), 90.0), math.inf if now is None else now - 0.02
    for method, matrix in [*ways, ("rotation", np.eye(3))]:
        if matrix is None or _extreme(matrix, w, h):
            continue
        turn = _turn(_through(lines, matrix))
        if turn is None and method == "rotation":
            continue
        # Corners and lines leave a small turn of the whole page. It is taken out with the rest.
        matrix = matrix if turn is None else _rotation(turn) @ matrix
        left = tilt(_through(lines, matrix))
        if left is None:
            left = 90.0  # it can be done, and nobody can say how well
        if left < least:
            best, least = (method, matrix, left), left - 0.05  # what comes later must be clearly better
        if left <= LEVEL:
            break
    return best


# Measuring ------------------------------------------------------------------------------------------------------
def _near(lines: Lines, limit: float) -> list[tuple[Any, Any]]:
    """(tilt in degrees, length) of the lines near level and of those near upright."""
    dx, dy = lines[:, 2] - lines[:, 0], lines[:, 3] - lines[:, 1]
    angle = (np.degrees(np.arctan2(dy, dx)) + 90) % 180 - 90
    off, length = (angle + 45) % 90 - 45, np.hypot(dx, dy)
    level = np.abs(angle) < 45
    return [(off[x], length[x]) for x in (level & (np.abs(off) <= limit), ~level & (np.abs(off) <= limit))]


def _middle(values: Any, weights: Any) -> float:
    order = np.argsort(values)
    return float(values[order][np.searchsorted(np.cumsum(weights[order]), weights.sum() / 2)])


def _runs_off(lines: Lines, w: int, h: int) -> bool:
    """Do rows or columns of the form end at the edge of the picture? A line along the edge is only the edge of the paper."""
    x, y = lines[:, [0, 2]], lines[:, [1, 3]]
    across = np.ptp(x, axis=1) > np.ptp(y, axis=1)
    near = 0.006 * max(w, h)
    ends = np.where(across, np.minimum(x.min(axis=1), w - x.max(axis=1)), np.minimum(y.min(axis=1), h - y.max(axis=1)))
    return int((ends < near).sum()) >= 3


def _turn(lines: Lines) -> float | None:
    both = [np.concatenate(x) for x in zip(*_near(lines, 15), strict=True)]
    return _middle(*both) if len(both[0]) >= ENOUGH else None


def tilt(lines: Lines) -> float | None:
    """The typical tilt of the worse kind of line. Level rows must not hide sides that lean, so both kinds are needed."""
    kinds = _near(lines, 15)
    return max(_middle(np.abs(off), length) for off, length in kinds) if min(len(off) for off, _ in kinds) >= ENOUGH else None


# Matrices -------------------------------------------------------------------------------------------------------
def _through(lines: Lines, matrix: Any) -> Lines:
    if not len(lines):
        return lines
    return cv2.perspectiveTransform(lines.reshape(-1, 1, 2), matrix).reshape(-1, 4)


def _rotation(degrees: float) -> Any:
    return np.vstack([cv2.getRotationMatrix2D((0, 0), degrees, 1), [0, 0, 1]])


def _from_corners(corners: Any) -> Any:
    if corners is None:
        return None
    a, b, c, d = corners
    w = max(math.dist(a, b), math.dist(d, c))
    h = max(math.dist(a, d), math.dist(b, c))
    return cv2.getPerspectiveTransform(corners.astype(np.float32), np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float32))


def _from_lines(lines: Lines, w: int, h: int) -> Any:
    """Moves both vanishing points to infinity. None when the lines do not say clearly where they are."""
    f = max(w, h) / 2
    centred = (lines - [w / 2, h / 2, w / 2, h / 2]) / f
    angle = (np.degrees(np.arctan2(centred[:, 3] - centred[:, 1], centred[:, 2] - centred[:, 0])) + 90) % 180 - 90
    across = _vanishing(centred[np.abs(angle) < 25])
    down = _vanishing(centred[np.abs(angle) > 65])
    if across is None or down is None:
        return None
    across, down = across * np.sign(across[0]), down * np.sign(down[1])
    m = np.column_stack([across, down, [0, 0, 1]])
    if abs(np.linalg.det(m)) < 0.1:
        return None
    return np.diag([f, f, 1]) @ np.linalg.inv(m) @ np.array([[1 / f, 0, -w / 2 / f], [0, 1 / f, -h / 2 / f], [0, 0, 1]])


def _vanishing(lines: Lines) -> Any:
    """Where most of these lines would meet (RANSAC, then the best fit)."""
    if len(lines) < ENOUGH:
        return None
    one, middle, way = np.ones((len(lines), 1)), (lines[:, :2] + lines[:, 2:]) / 2, lines[:, 2:] - lines[:, :2]
    each = np.cross(np.hstack([lines[:, :2], one]), np.hstack([lines[:, 2:], one]))
    each /= np.linalg.norm(each[:, :2], axis=1, keepdims=True)
    length = np.linalg.norm(way, axis=1)
    way /= length[:, None]
    random, best, score = np.random.default_rng(0), None, 0.0
    for _ in range(500):
        i, j = random.choice(len(lines), 2, replace=False)
        p = np.cross(each[i], each[j])
        to = p[:2] - p[2] * middle
        agree = np.abs(way[:, 0] * to[:, 1] - way[:, 1] * to[:, 0]) < math.sin(math.radians(0.5)) * (np.linalg.norm(to, axis=1) + 1e-12)
        if length[agree].sum() > score:
            best, score = agree, float(length[agree].sum())
    if best is None or best.sum() < ENOUGH or score < 0.5 * length.sum():
        return None
    p = np.linalg.svd(each[best] * length[best, None])[2][-1]
    size = float(np.linalg.norm(p[:2]))
    return p / size if size > 1.5 * abs(p[2]) else None  # lines that meet on or near the page are noise


def _extreme(matrix: Any, w: int, h: int) -> bool:
    """Would this stretch the picture more than any real photo of a form needs?"""
    ends = matrix @ np.array([[0, 0, 1], [w, 0, 1], [w, h, 1], [0, h, 1], [w / 2, h / 2, 1]], np.float64).T
    depth = ends[2] / ends[2][4]
    if depth.min() < 0.6 or depth.max() > 1.7:
        return True
    size = np.ptp(ends[:2] / ends[2], axis=1)
    return bool(size[0] * size[1] > 4 * w * h)


def _canvas(matrix: Any, w: int, h: int) -> tuple[Any, tuple[int, int]]:
    """The matrix moved so that the whole picture fits on a canvas of this size."""
    ends = cv2.perspectiveTransform(np.array([[[0, 0], [w, 0], [w, h], [0, h]]], np.float64), matrix)[0]
    low = np.floor(ends.min(axis=0))
    across, down = np.ceil(ends.max(axis=0) - low)
    return np.array([[1, 0, -low[0]], [0, 1, -low[1]], [0, 0, 1]]) @ matrix, (int(across), int(down))
