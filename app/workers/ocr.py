"""Reading print with OCR. It helps to find and match things on a form. It never reads a number that counts."""
import csv
import difflib
import io
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass

import cv2

from app.workers.images import SCAN, BadImage, Image, clean, grey, shrink

OCR_WIDTH = 2000
LANDMARKS = (
    "independent", "electoral", "commission", "presidential", "election", "results", "polling", "station", "constituency",
    "county", "candidate", "obtained", "registered", "rejected", "objected", "disputed", "declaration",
    "undersigned", "presiding", "deputy", "agents", "refusal", "comments", "valid",
)
ONCE = ("declaration", "undersigned", "deputy", "refusal", "comments", "registered")  # printed once on a station form


@dataclass(frozen=True)
class Word:
    text: str
    x: float
    y: float  # middle of the word
    w: float
    h: float


def run(command: list[str], image: Image) -> str:
    png = cv2.imencode(".png", image)[1].tobytes()
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    try:
        done = subprocess.run(command, input=png, capture_output=True, check=False, timeout=60, env=env)
    except subprocess.TimeoutExpired as e:
        raise BadImage("reading the print took too long") from e
    return done.stdout.decode(errors="replace")


def check_ocr() -> None:
    """Without its language files OCR reads nothing and says so only on standard error: every form would fail quietly."""
    listed = subprocess.run(["tesseract", "--list-langs"], capture_output=True, check=True, text=True).stdout.split()
    if missing := {"eng", "osd"} - set(listed):
        raise RuntimeError(f"tesseract has no language files for: {', '.join(sorted(missing))}")


def words(image: Image, white: float = SCAN) -> list[Word]:
    """Printed words with their places, in the coordinates of `image`."""
    f = OCR_WIDTH / image.shape[1]
    g = cv2.resize(clean(image, white), None, fx=f, fy=f, interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)
    out = []
    for r in csv.DictReader(io.StringIO(run(["tesseract", "-", "-", "--psm", "11", "tsv"], g)), delimiter="\t",
                            quoting=csv.QUOTE_NONE):
        if (r["text"] or "").strip():
            x, y, w, h = (int(r[k]) / f for k in ("left", "top", "width", "height"))
            out.append(Word(r["text"].strip(), x, y + h / 2, w, h))
    return out


def turned_by(image: Image) -> int:
    """Tesseract's guess of how far to turn the page clockwise. Only a first guess: the landmarks decide."""
    found = re.search(r"Rotate: (\d+)", run(["tesseract", "-", "-", "--psm", "0"], shrink(grey(image), 2500)))
    return int(found[1]) if found else 0


def qr(page: Image) -> str:
    """The QR code at the top of the page. On 2025 forms it holds the station code followed by the form number."""
    top = grey(page)[: page.shape[0] // 6]
    for scale in (1.0, 0.6, 1.5, 0.8, 2.0):
        view = cv2.resize(top, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
        text = run(["zbarimg", "-q", "--raw", "-Sdisable", "-Sqrcode.enable", "-"], view).strip()
        if text:
            return text.splitlines()[0]
    return ""


def near(text: str, target: str) -> bool:
    """Same word, allowing for a misread letter in longer words."""
    text = re.sub(r"[^a-z]", "", text.lower())
    if len(target) < 5 or abs(len(text) - len(target)) > 2:
        return text == target
    return difflib.SequenceMatcher(None, text, target).ratio() >= 0.8


def station_code(page: Image, found: list[Word]) -> str:
    """The printed 15-digit code to the right of the first word "Code"."""
    h, w = page.shape[:2]
    for text in (re.sub(r"\D", "", x.text) for x in found if x.y < h * 0.35):
        if len(text) == 15:
            return text
    labels = sorted((x for x in found if near(x.text, "code") and x.x > w * 0.5 and x.y < h * 0.35), key=lambda x: x.y)
    if not labels:
        return ""
    at = labels[0]
    crop = grey(page)[max(0, int(at.y - 1.6 * at.h)): int(at.y + 1.6 * at.h), int(at.x + at.w * 1.2): int(at.x + at.w * 6)]
    if not crop.size:
        return ""
    big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    text = run(["tesseract", "-", "-", "--psm", "7", "-c", "tessedit_char_whitelist=0123456789"], big)
    match = re.search(r"(?<!\d)\d{15}(?!\d)", text)
    return match[0] if match else ""


def several_forms(found: list[Word], names: Iterable[str], shape: tuple[int, ...]) -> bool:
    """Do words that a form prints once stand in two places far from each other? Party agents often share a name with a
    candidate and sign below, so a few repeated names alone prove nothing."""

    def twice(word: str) -> bool:
        at = [w for w in found if near(w.text, word)]
        return any(abs(a.x - b.x) > shape[1] / 4 or abs(a.y - b.y) > shape[0] / 3 for a in at for b in at)

    parts = [t for name in names for t in re.findall(r"[a-z]{5,}", name.lower())]
    once = [t for t in parts if parts.count(t) == 1]
    printed, repeated = sum(map(twice, ONCE)), sum(map(twice, once))
    return printed + repeated >= 3 and (printed > 0 or repeated >= len(once) / 2)


def landmarks(found: list[Word]) -> int:
    """How many of the words printed on every form can be read: high only when the page is upright."""
    return sum(any(near(w.text, t) for t in LANDMARKS) for w in found)
