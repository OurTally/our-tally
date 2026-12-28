"""Drawn pages with a table, for the tests of rows and their pictures."""
import cv2
import numpy as np

from app.workers import layout
from app.workers.images import Image


def drawn(text_end: int = 230) -> tuple[Image, layout.Block]:
    page = np.full((700, 1100, 3), 235, np.uint8)
    cv2.line(page, (300, 100), (300, 500), (0, 0, 0), 4)
    cv2.line(page, (860, 100), (860, 500), (0, 0, 0), 4)
    return page, layout.Block(("a", "b", "c"), (200, 294, 388), 94, (0, 300), (300, 860), text_end, 1000)


def write(page: Image, text: str, x: int, y: int, size: float = 1.8, thick: int = 5) -> None:
    cv2.putText(page, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, size, (60, 30, 30), thick)
