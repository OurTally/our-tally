"""What app/rescue.py asks about a straightened page: which way up it is, what the treatment lost, and what nobody can read."""
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import cv2
import numpy as np

Image = Any  # a BGR or grey numpy array
TURNS = (0, 90, 180, 270)
WORDS = 8  # with fewer than this read, nobody knows which way up the page is
CLEAR = 60  # words that are read on a station form that is easy to read
BLURRED = 0.0017  # of the longer side: how far an edge may spread before small print is lost


def upright(grey: Image) -> tuple[int, bool, dict[int, int]]:
    """(degrees to turn clockwise, is it certain, words read each way). Print can only be read when the page is upright.
    Tesseract's own guess of the way up is not used: it was sure that an upright results form lay upside down."""
    f = min(1.0, 2500 / max(grey.shape))
    small = cv2.resize(grey, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    with ThreadPoolExecutor(4) as pool:
        words = dict(zip(TURNS, pool.map(lambda turn: _words(np.rot90(small, -turn // 90)), TURNS), strict=True))
    best, second = sorted(TURNS, key=lambda turn: -words[turn])[:2]
    certain = words[best] >= WORDS and words[best] >= 3 * words[second]
    return best if certain else 0, certain, words


def _words(image: Image) -> int:
    """How many words of at least 4 letters Tesseract reads with confidence."""
    png = cv2.imencode(".png", image)[1].tobytes()
    said = subprocess.run(["tesseract", "-", "-", "--psm", "11", "tsv"], input=png, capture_output=True, check=True,
                          env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout.decode()
    rows = (line.split("\t") for line in said.splitlines()[1:])
    return sum(len(r) == 12 and float(r[10]) >= 80 and re.fullmatch(r"[^\W\d_]{4,}", r[11].strip(".,:;()")) is not None for r in rows)


def _ink(grey: Image) -> Image:
    """How much darker each point is than what is around it. Shade and folds, which are wide, are no ink."""
    size = max(9, min(grey.shape) // 60) | 1
    return cv2.morphologyEx(grey, cv2.MORPH_BLACKHAT, np.ones((size, size), np.uint8))


def lost_marks(colour: Image, sheet: Image, normalized: Image) -> int:
    """Marks on the page that are clearly darker than what is around them, and nearly white in the normalized picture."""
    small = cv2.resize(normalized, colour.shape[1::-1], interpolation=cv2.INTER_AREA)
    ink = _ink(cv2.GaussianBlur(cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY), (0, 0), 1))
    some = ink[::3, ::3]
    middle = float(np.median(some))
    noise = 1.4826 * max(1.0, float(np.median(np.abs(some - middle))))
    marks = ((ink > max(middle + 5 * noise, 18)) & _inner(sheet)).astype(np.uint8)
    count, label, stats, _ = cv2.connectedComponentsWithStats(marks, connectivity=8)
    darkest = np.full(count, 255, np.uint8)
    np.minimum.at(darkest, label.ravel(), small.ravel())
    return int(((stats[:, cv2.CC_STAT_AREA] >= 25) & (darkest > 215))[1:].sum())


def _inner(sheet: Image) -> Any:
    size = max(sheet.shape) // 60 | 1
    return cv2.erode(sheet, np.ones((size, size), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=255) > 0


def unreadable(colour: Image, sheet: Image) -> list[dict[str, Any]]:
    """Parts of the page that are out of focus or burnt out by light, in pixels of the colour picture."""
    grey, inner = cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY), _inner(sheet)
    if not inner.any():
        return []
    step = max(grey.shape) // 14
    bright, found = float(np.median(grey[inner][::9])), list[dict[str, Any]]()
    for y, x, width in edges(grey, inner, step):
        part = np.s_[y:y + step, x:x + step]
        burnt = bright < 235 and (colour[part].min(axis=2) >= 252).mean() > 0.5
        if burnt or (width is not None and width > max(BLURRED * max(grey.shape), 3.6)):
            found.append({"why": "burnt out by light" if burnt else "out of focus", "x": x, "y": y,
                          "width": min(step, grey.shape[1] - x), "height": min(step, grey.shape[0] - y)})
    return found


def edges(grey: Image, inner: Any, step: int) -> list[tuple[int, int, float | None]]:
    """(y, x, over how many pixels an edge of ink spreads) for each square of the page. None where there is hardly any ink."""
    calm = cv2.GaussianBlur(grey, (0, 0), 1)
    ink = _ink(calm)
    slope = cv2.magnitude(cv2.Sobel(calm, cv2.CV_32F, 1, 0, scale=1 / 8), cv2.Sobel(calm, cv2.CV_32F, 0, 1, scale=1 / 8))
    found: list[tuple[int, int, float | None]] = []
    for y in range(0, grey.shape[0], step):
        for x in range(0, grey.shape[1], step):
            part = np.s_[y:y + step, x:x + step]
            if inner[part].mean() >= 0.9:
                dark, steep = float(np.percentile(ink[part], 99)), float(np.percentile(slope[part], 99))
                found.append((y, x, dark / max(steep, 0.1) if dark >= 20 else None))
    return found
