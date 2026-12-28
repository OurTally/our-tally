"""Finds the page and its ruled lines in a picture, for app/straightener.py."""
import math
from typing import Any

import cv2
import numpy as np

Image = Any  # a BGR or grey numpy array
Lines = Any  # rows of x0, y0, x1, y1


TRIES = ((0.08, 0.72), (0.05, 0.72), (0.08, 0.80), (0.05, 0.80), (0.05, 0.87))  # (length, how light a line may be), strict first


def find_sheet(image: Image) -> tuple[Any, Image]:
    """The bright page on something darker: (its corners from the top left clockwise, or None; a picture with the page in 255)."""
    whole = np.full(image.shape[:2], 255, np.uint8)
    f = 800 / max(image.shape[:2])
    grey = cv2.cvtColor(cv2.resize(image, None, fx=f, fy=f, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    grey = cv2.GaussianBlur(grey, (0, 0), 2)
    h, w = grey.shape
    mask = cv2.threshold(grey, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
    mask = cv2.morphologyEx(cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((25, 25), np.uint8)), cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    shapes = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    hull = cv2.convexHull(max(shapes, key=cv2.contourArea)) if shapes else None
    if hull is None or not 0.2 * h * w < cv2.contourArea(hull) < 0.95 * h * w:
        return None, whole
    sheet = cv2.fillConvexPoly(np.zeros_like(whole), np.rint(hull / f).astype(np.int32), 255)
    x, y = hull[:, 0, 0], hull[:, 0, 1]
    if x.min() < 3 or y.min() < 3 or x.max() > w - 4 or y.max() > h - 4:
        return None, sheet  # a corner on the edge of the picture is not the page's corner
    for loose in (0.01, 0.02, 0.03, 0.05):
        four = cv2.approxPolyDP(hull, loose * cv2.arcLength(hull, True), True)
        if len(four) == 4:
            p = four.reshape(4, 2).astype(np.float64)
            down, across = p.sum(axis=1), p[:, 1] - p[:, 0]
            order = [int(i) for i in (down.argmin(), across.argmin(), down.argmax(), across.argmax())]
            return (p[order] / f if len(set(order)) == 4 else None), sheet
    return None, sheet


def ruled_lines(image: Image, sheet: Image) -> Lines:
    """The ruled lines of the form. It looks for paler and shorter ones only while there are too few in both directions: the
    coloured pattern and the grain of a table look like pale lines."""
    f = min(1.0, 1800 / max(image.shape[:2]))
    b, g, r = cv2.split(image)
    ink = cv2.resize(cv2.max(cv2.max(b, g), r), None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    paper = cv2.GaussianBlur(cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((31, 31), np.uint8)), (0, 0), 10)
    even = ink.astype(np.float32) / np.maximum(paper, 1)
    # The page's own edge, and the edge of what a warp added, are no lines of the form.
    sheet = cv2.resize(sheet, ink.shape[::-1], interpolation=cv2.INTER_NEAREST)
    even[cv2.erode(sheet, np.ones((19, 19), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=255) == 0] = 1
    best, most = np.empty((0, 4)), -1
    for length, light in TRIES:
        dark = (even < light).astype(np.uint8)
        kinds = [_strokes(dark, length * min(ink.shape)), _strokes(dark.T, length * min(ink.shape))[:, [1, 0, 3, 2]]]
        fewest = min(map(len, kinds))
        if fewest > most:
            best, most = np.vstack(kinds), fewest
        if fewest >= 10:
            break
    return best / f


def _strokes(dark: Image, length: float) -> Lines:
    """One line fitted through each long, thin, nearly level piece of ink."""
    dark = np.ascontiguousarray(dark)
    runs = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, 7), np.uint8))  # drops letters and lines that cross
    count, label, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(runs, np.ones((3, 11), np.uint8)), connectivity=8)
    found = []
    for i in range(1, count):
        x, y, w, h, _ = stats[i]
        if w <= length or h > 0.3 * w:
            continue
        down, along = np.nonzero((label[y:y + h, x:x + w] == i) & (runs[y:y + h, x:x + w] > 0))
        if len(along) < 0.5 * w or np.ptp(along) < length:
            continue
        slope, start = np.polyfit(along, down, 1)
        if math.sqrt(np.mean((down - slope * along - start) ** 2)) > 2.5:  # a blob, a shadow or several strokes
            continue
        low, high = float(along.min()), float(along.max())
        found.append([x + low, y + slope * low + start, x + high, y + slope * high + start])
    return np.array(found, np.float64) if found else np.empty((0, 4))
