"""Opens the pages of a file for app/rescue.py, also a picture that was only half uploaded."""
import math
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pypdfium2 as pdfium
from pypdfium2 import raw as pdfium_c

from app.normalizer import Image

TYPES = (".pdf", ".png", ".jpg", ".jpeg")


def pages(source: Path, data: bytes) -> Iterator[tuple[Image, int | None, bool]]:
    """(page in colour, dots per inch it was drawn at; None for a picture, which keeps its size; is the file whole)."""
    if source.suffix.lower() != ".pdf":
        image = _decode(data)
        whole = image is not None
        if image is None:
            image = _decode(half_png(data) if data.startswith(b"\x89PNG") else data + b"\xff\xd9")
        if image is None:
            raise ValueError("the picture cannot be opened")
        yield image, None, whole
        return
    for page in pdfium.PdfDocument(data):
        dpi = 300 if _scan_dpi(page) >= 295 else 200
        image = page.render(scale=dpi / 72).to_numpy()
        yield (image[:, :, :3].copy() if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)), dpi, True


def _decode(data: bytes) -> Image:
    """OpenCV applies the EXIF turn."""
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None


def half_png(data: bytes) -> bytes:
    """The rows that did arrive, with black where the rest is missing. Empty when not even the first row did."""
    kinds, packed, at = list[tuple[bytes, bytes]](), b"", 8
    while at + 8 <= len(data):
        size, kind = int.from_bytes(data[at:at + 4], "big"), data[at + 4:at + 8]
        if kind == b"IDAT":
            packed += data[at + 8:at + 8 + size]
        elif kind in (b"IHDR", b"PLTE", b"eXIf") and at + 8 + size <= len(data):
            kinds.append((kind, data[at + 8:at + 8 + size]))
        at += 12 + size
    if not kinds or kinds[0][0] != b"IHDR" or len(kinds[0][1]) != 13 or kinds[0][1][12]:  # the last one: rows are interlaced
        return b""
    head = kinds[0][1]
    wide, high = int.from_bytes(head[:4], "big"), int.from_bytes(head[4:8], "big")
    row = 1 + math.ceil(wide * head[8] * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(head[9], 1) / 8)
    if row * high > 2 ** 30:
        return b""
    try:
        rows = zlib.decompressobj().decompress(packed, row * high)
    except zlib.error:
        return b""
    if len(rows) < row:
        return b""
    rows = rows[: len(rows) // row * row]
    kinds += [(b"IDAT", zlib.compress(rows + bytes(row * high - len(rows)), 1)), (b"IEND", b"")]
    return data[:8] + b"".join(len(x).to_bytes(4, "big") + k + x + zlib.crc32(k + x).to_bytes(4, "big") for k, x in kinds)


def _scan_dpi(page: Any) -> float:
    """The detail of the largest picture on the page."""
    best = (0.0, 0.0)
    for x in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]):
        left, bottom, right, top = x.get_bounds()
        size = (right - left) * (top - bottom)
        if size > 0:
            width, height = x.get_px_size()
            best = max(best, (size, 72 * math.sqrt(width * height / size)))
    return best[1]
