"""Make a page legible: faint pencil, coloured security patterns, shadows, stains. It changes only tone and scale. Nothing is drawn,
filled in or guessed, so it cannot invent a digit. app/rescue.py uses it for whole files, app/workers/images.py for one picture.

When a page comes out badly:
  faint writing disappears: lower k             the background is too busy: raise k by 0.1, not above 1.0 before the
  strokes are too light: raise gamma             faintest writing was checked. A high k cleans a page by erasing pencil
  coloured ink fades: channel gray or min"""
import math
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

Image = Any  # a BGR or grey numpy array


@dataclass(frozen=True)
class Settings:
    k: float = 0.8
    gamma: float = 2.5
    channel: str = "max"

    def __post_init__(self) -> None:
        if self.gamma <= 0 or self.channel not in ("max", "gray", "min") or not math.isfinite(self.k + self.gamma):
            raise ValueError("gamma must be above 0, and channel one of max, gray, min")


@dataclass(frozen=True)
class Tone:
    sigma: float
    b: float  # black point
    w: float  # white point


def normalize(page: Image, settings: Settings) -> tuple[Image, Tone]:
    """The page in grey, twice as large, with an even white background."""
    return tone(flatten(page, settings.channel), settings)


def flatten(page: Image, channel: str) -> Image:
    """How light each point is, next to the paper around it: 1 is paper. Twice as large."""
    b, g, r = cv2.split(page)
    ink = cv2.max(cv2.max(b, g), r) if channel == "max" else cv2.min(cv2.min(b, g), r)
    if channel == "gray":
        ink = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    ink = cv2.GaussianBlur(cv2.resize(ink, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC), (0, 0), 1.6)
    s = math.ceil(max(15, min(ink.shape) / 40)) | 1
    paper: Image = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((s, s), np.uint8)).astype(np.float32)
    # So wide a blur looks the same on a smaller picture, and takes a small part of the time.
    less = max(1, s // 16)
    size = (max(1, ink.shape[1] // less), max(1, ink.shape[0] // less))
    paper = cv2.GaussianBlur(cv2.resize(paper, size, interpolation=cv2.INTER_AREA), (0, 0), s / 2 / less)
    paper = cv2.resize(paper, ink.shape[::-1], interpolation=cv2.INTER_LINEAR)
    return ink.astype(np.float32) / np.maximum(paper, 1)


def tone(n: Image, settings: Settings) -> tuple[Image, Tone]:
    """Paper to white and ink to black."""
    some = n[::3, ::3]  # a ninth of the points gives the same figures
    middle = float(np.median(some))
    sigma = 1.4826 * float(np.median(np.abs(some - middle)))
    w = min(max(middle - settings.k * sigma, 0.60), 0.98)
    b = min(float(np.percentile(some, 0.5)), w - 0.20)
    out = 255 * cv2.pow(np.clip((n - b) / (w - b), 0, 1), settings.gamma)
    return np.rint(out).astype(np.uint8), Tone(sigma, b, w)
