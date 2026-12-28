"""Ordinary picture work, no AI: open a file, set it upright and straight, even out the light."""
import threading
from typing import Any

import cv2
import numpy as np
import pypdfium2 as pdfium

from app import normalizer
from app.open_file import MAX_PIXELS

cv2.setNumThreads(1)
Image = Any  # a BGR or grey numpy array; OpenCV's own types do not fit together under mypy
PDF_LOCK = threading.Lock()  # PDFium is not safe to use from two threads
LONG_SIDE = 4200
MAX_SHAPE = 4  # a page is never this many times longer than it is wide
SCAN, PHOTO = 0.75, 0.95  # see clean(): scans have a tinted pattern behind the print; photos are faint


class BadImage(Exception):
    """The file cannot be turned into a usable picture."""


# Opening ----------------------------------------------------------------------------------------------------
def open_page(data: bytes, media_type: str, number: int = 0) -> tuple[Image, int]:
    """One page as a picture, the first if not told otherwise, and how many pages the file has."""
    image, pages = render(data, number) if media_type == "application/pdf" else (shrink(decode(data), LONG_SIDE), 1)
    short, long = sorted(image.shape[:2])
    if short < 500:
        raise BadImage("picture is too small to read")
    if long > MAX_SHAPE * short:  # made as wide as OCR needs, a thin strip would fill the memory
        raise BadImage("picture is too long and thin to be a form")
    return image, pages


def render(data: bytes, number: int) -> tuple[Image, int]:
    try:
        with PDF_LOCK:
            pdf = pdfium.PdfDocument(data)
            w, h = pdf[number].get_size()
            image = pdf[number].render(scale=min(300 / 72, LONG_SIDE / max(w, h, 1))).to_numpy()
            return (image[:, :, :3] if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)).copy(), len(pdf)
    except (pdfium.PdfiumError, cv2.error, ValueError, IndexError, MemoryError) as e:
        raise BadImage(f"PDF cannot be opened: {e}") from e


def decode(data: bytes) -> Image:
    if pixels(data) > MAX_PIXELS:
        raise BadImage("picture is too large")
    try:
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except cv2.error as e:
        raise BadImage("picture is damaged") from e
    if image is None:
        raise BadImage("picture cannot be opened")
    return image


def pixels(data: bytes) -> int:
    """Width x height from the header of a PNG or JPEG, so that a huge picture is refused before it fills the memory."""
    if data.startswith(b"\x89PNG"):
        return int.from_bytes(data[16:20]) * int.from_bytes(data[20:24])
    at = 2
    while at + 9 < len(data) and data[at] == 0xFF:
        kind = data[at + 1]
        if 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):  # start of frame
            return int.from_bytes(data[at + 5: at + 7]) * int.from_bytes(data[at + 7: at + 9])
        at += 1 if kind == 0xFF else 2 + int.from_bytes(data[at + 2: at + 4])
    raise BadImage("picture has no size")


def picture_tokens(jpeg: bytes) -> int:
    """A generous count. GPT counts about one token for 1,000 pixels and Claude one for 750, up to 4,800 for a picture."""
    try:
        return min(5000, 100 + pixels(jpeg) // 700)
    except BadImage:
        return 5000


def shrink(image: Image, long_side: int) -> Image:
    f = long_side / max(image.shape[:2])
    return image if f >= 1 else cv2.resize(image, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)


def jpeg(image: Image, long_side: int = LONG_SIDE, quality: int = 90) -> bytes:
    return cv2.imencode(".jpg", shrink(image, long_side), [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()


def turn(image: Image, degrees: int) -> Image:
    """Turn clockwise by 0, 90, 180 or 270 degrees."""
    return np.rot90(image, -(degrees // 90) % 4).copy()


def grey(image: Image) -> Image:
    return image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def clean(image: Image, white: float = SCAN) -> Image:
    """Grey, evenly lit, with the pale tint printed behind the form removed: only print and pen stay dark.
    Anything lighter than `white`, as a share of the paper's own brightness, becomes white."""
    g = grey(image)
    small = cv2.resize(g, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    paper = cv2.blur(cv2.dilate(small, np.ones((9, 9), np.uint8)), (25, 25))
    paper = cv2.resize(paper, (g.shape[1], g.shape[0])).astype(np.float32)
    share = g / np.maximum(paper, 1)
    return np.clip((share - 0.25) / (white - 0.25) * 255, 0, 255).astype(np.uint8)


# How a picture sent to AI looks. The choice comes from measured reading accuracy, never from how it looks to us.
# Finding the tables, OCR and the ink check never use this. The name is saved with every reading: a changed treatment
# needs a new name.
LOOKS = {"first_1": "plain-1", "first_2": "plain-1", "second": "plain-1"}


def look(picture: bytes, name: str) -> bytes:
    """Give a stored JPEG its light, contrast and colour treatment."""
    if name == "plain-1":
        return picture
    raise ValueError(f"unknown look: {name}")


def normalized(picture: bytes) -> bytes:
    """A stored JPEG in grey with the pattern, stains and shadows gone and faint writing darker. It is shown beside the
    colour picture and never alone. Evidence: on 16 forms the first two models read 96.4% of the numbers on the 8 hard ones
    right with both pictures and 94.8% with the colour one, and all 192 on the easy ones. Alone it added two mistakes there."""
    image = decode(picture)
    grey = normalizer.normalize(image, normalizer.Settings())[0]
    return jpeg(cv2.resize(grey, (image.shape[1], image.shape[0]), interpolation=cv2.INTER_AREA))


# Straightening ----------------------------------------------------------------------------------------------
def straighten(page: Image) -> Image:
    """Turn by a few degrees so that the long printed lines are level."""
    small = shrink(grey(page), 1600)
    lines = cv2.HoughLinesP(cv2.Canny(small, 60, 180), 1, np.pi / 1800, 150, minLineLength=small.shape[1] // 4, maxLineGap=8)
    if lines is None:
        return page
    flat = lines.reshape(-1, 4).astype(float)
    angles = np.degrees(np.arctan2(flat[:, 3] - flat[:, 1], flat[:, 2] - flat[:, 0]))
    angles = angles[np.abs(angles) < 12]
    if len(angles) < 5 or abs(float(np.median(angles))) < 0.05:
        return page
    return rotate(page, float(np.median(angles)))


def rotate(page: Image, degrees: float) -> Image:
    """Turn a little, counterclockwise. The picture grows, so that no corner of the paper is lost."""
    h, w = page.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), degrees, 1)
    wide, high = (int(np.ceil(v)) for v in np.abs(m[:, :2]) @ (w, h))
    m[:, 2] += (wide - w) / 2, (high - h) / 2
    return cv2.warpAffine(page, m, (wide, high), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
