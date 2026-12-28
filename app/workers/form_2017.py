"""The 2017 Form 34A: undo turn, tilt and perspective by matching a photo to a reference photo of the same form, and know
where its tables are. Only for that election: another year's form has other places."""
from datetime import date
from functools import cache
from typing import Any

import cv2
import numpy as np

from app.workers.images import PHOTO, Image, grey, open_page, rotate, shrink, turn
from app.workers.layout import COUNTS, Block, Layout
from app.workers.ocr import LANDMARKS, Word, near, words

ELECTION = date(2017, 8, 8)
SIDE = 1600  # long side used for matching


def features(image: Image) -> tuple[Any, Any, float]:
    small = shrink(image, SIDE)
    g = cv2.createCLAHE(3, (8, 8)).apply(grey(small))
    points, about = cv2.SIFT.create(8000, contrastThreshold=0.02).detectAndCompute(g, None)
    return points, about, small.shape[0] / image.shape[0]


@cache
def reference_features(reference: bytes) -> tuple[tuple[int, int], Any, Any, float, list[Word]]:
    image, _ = open_page(reference, "image/jpeg")
    return (image.shape[0], image.shape[1]), *features(image), words(image, PHOTO)


def possible(matrix: Any, size: tuple[int, int], seen: tuple[int, ...]) -> bool:
    """Would the edge of the whole page make an ordinary shape, large enough to read, in a photo of the size `seen`?"""
    h, w = size
    try:
        edge = cv2.perspectiveTransform(np.array([[[0, 0], [w, 0], [w, h], [0, h]]], np.float32), np.linalg.inv(matrix))
    except np.linalg.LinAlgError:
        return False
    return cv2.isContourConvex(edge.reshape(-1, 1, 2)) and abs(cv2.contourArea(edge)) >= 0.1 * seen[0] * seen[1]


def place(a: Any, b: Any, size: tuple[int, int], seen: tuple[int, ...]) -> tuple[Any, Any] | None:
    """The change of view that takes most points `a` of the photo to `b` of the reference, and which points it fits."""
    if len(a) < 60:
        return None
    best = None
    for seed in range(8):  # one search often ends in a useless answer; a search takes only milliseconds
        order = np.random.default_rng(seed).permutation(len(a))
        matrix, mask = cv2.findHomography(a[order], b[order], cv2.USAC_MAGSAC, 12.0)
        if matrix is None:
            continue
        used = np.zeros(len(a), bool)
        used[order[mask.ravel() == 1]] = True
        if used.sum() >= 60 and possible(matrix, size, seen) and (best is None or used.sum() > best[1].sum()):
            best = matrix, used
    return best


def match_reference(image: Image, reference: bytes) -> tuple[Image, Image, bool] | None:
    """Undo turn, tilt and perspective together by matching the photo to the reference. Returns that page, the photo only
    turned upright, and whether a second form lies beside this one."""
    (h, w), points, about, rf, _ = reference_features(reference)
    mine, mine_about, f = features(image)
    if mine_about is None or len(mine) < 20:
        return None
    cv2.setRNGSeed(0)  # the search trees are random: the same photo must always give the same crops
    pairs = cv2.FlannBasedMatcher({"algorithm": 1, "trees": 4}, {"checks": 64}).knnMatch(mine_about, about, k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.8 * p[1].distance]
    a = np.array([mine[m.queryIdx].pt for m in good], np.float32).reshape(-1, 2) / f
    b = np.array([points[m.trainIdx].pt for m in good], np.float32).reshape(-1, 2) / rf
    found = place(a, b, (h, w), image.shape)
    if found is None:
        return None
    matrix, used = found
    other = place(a[~used], b[~used], (h, w), image.shape)
    middle = np.array([[[w / 2, h / 2]]], np.float32)
    here, there = (cv2.perspectiveTransform(middle, np.linalg.inv(m))[0, 0] for m in (matrix, other[0] if other else matrix))
    several = bool(np.abs(here - there).max() > 0.2 * max(image.shape[:2]))
    ax, ay = here
    (x, y), (x1, y1) = cv2.perspectiveTransform(np.array([[[ax, ay], [ax + 50, ay]]], np.float32), matrix)[0]
    slant = float(np.degrees(np.arctan2(y1 - y, x1 - x)))
    turned = round(slant / 90) * 90
    upright = rotate(turn(image, turned % 360), turned - slant)
    return cv2.warpPerspective(image, matrix, (w, h), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255)), upright, several


def reference_shift(found: list[Word], reference: bytes) -> tuple[float, float] | None:
    """How far the printed landmarks sit from where the reference has them. None when too few are found or they disagree."""
    (_, w), _, _, _, known = reference_features(reference)
    moves = []
    for word in found:
        target = next((t for t in LANDMARKS if near(word.text, t)), None)
        same = [(word.x - k.x, word.y - k.y) for k in known if target and near(k.text, target)]
        if same:
            moves.append(min(same, key=lambda m: m[0] ** 2 + m[1] ** 2))
    moves = [m for m in moves if max(abs(m[0]), abs(m[1])) < w / 12]
    if len(moves) < 8:
        return None
    middle = np.median(moves, axis=0)
    if np.median(np.abs(np.array(moves) - middle), axis=0).max() > w / 120:
        return None
    return float(middle[0]), float(middle[1])


def layout_2017(shape: tuple[int, ...], dx: float, dy: float) -> Layout:
    """Table places measured on the 3120 x 4160 reference of the 2017 Form 34A, which has eight candidates."""
    s, h = shape[1] / 3120, shape[0] / 4160

    def x(a: float, b: float) -> tuple[int, int]:
        return int((a + 93.6) * s + dx), int((b + 93.6) * s + dx)

    def rows(first: float, step: float, n: int) -> tuple[float, ...]:
        return tuple((811.2 + first + step * (i + 0.5)) * h + dy for i in range(n))

    names = (*(f"candidate_{i}" for i in range(1, 9)), "total")
    votes = Block(names, rows(243, 93.6, 9), 93.6 * h, x(200, 1490), x(1490, 2735), x(1090, 0)[0], min(shape[1], x(0, 2922)[1]))
    counts = Block(COUNTS, rows(1157, 84, 5), 84 * h, x(210, 1128), x(1128, 1452), x(1128, 0)[0], x(0, 1480)[1])
    return Layout((max(0, int(93.6 * s + dx)), int(811 * h + dy), shape[1], int(2434 * h + dy)), (votes, counts))
