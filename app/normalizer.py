"""Make hard-to-read scans legible: faint pencil, coloured security patterns, shadows, stains.

    uv run python -m app.normalizer FILE_OR_FOLDER... --out FOLDER [--k 0.8] [--gamma 2.5] [--channel max]

For every page of a PDF, PNG or JPG it writes three new files, and never touches the original:
  NAME-p1-normalized.png   the whole page, upright, grey, twice as large
  NAME-p1-colour.png       the same page upright in its own colours: grey hides different inks, which can show overwriting
  NAME-p1.json             SHA-256 of the source, the settings, and the sigma, black point and white point that were used

It changes only tone, scale and rotation. Nothing is drawn, filled in or guessed, so it cannot invent a digit.
When it cannot tell which way up a page is, it leaves the page as it lay and says so (exit code 2).

Settings, when a page comes out badly:
  faint writing disappears: lower --k            the background is too busy: raise --k by 0.1, not above 1.0 before the
  strokes are too light: raise --gamma             faintest writing was checked. A high k cleans a page by erasing pencil
  coloured ink fades: --channel gray or min"""
import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pypdfium2 as pdfium
from pypdfium2 import raw as pdfium_c

Image = Any  # a BGR or grey numpy array
TYPES = (".pdf", ".png", ".jpg", ".jpeg")
TURNS = (0, 90, 180, 270)
WORDS = 8  # with fewer than this read, nobody knows which way up the page is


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
    if settings.channel == "gray":
        ink: Image = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    else:
        ink = page.max(axis=2) if settings.channel == "max" else page.min(axis=2)
    ink = cv2.GaussianBlur(cv2.resize(ink, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC), (0, 0), 1.6)
    s = math.ceil(max(15, min(ink.shape) / 40)) | 1
    paper: Image = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((s, s), np.uint8)).astype(np.float32)
    paper = cv2.GaussianBlur(paper, (0, 0), s / 2)
    n = ink.astype(np.float32) / np.maximum(paper, 1)
    middle = float(np.median(n))
    sigma = 1.4826 * float(np.median(np.abs(n - middle)))
    w = min(max(middle - settings.k * sigma, 0.60), 0.98)
    b = min(float(np.percentile(n, 0.5)), w - 0.20)
    out = 255 * np.clip((n - b) / (w - b), 0, 1) ** settings.gamma
    return np.rint(out).astype(np.uint8), Tone(sigma, b, w)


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


def pages(source: Path, data: bytes) -> Iterator[tuple[Image, int | None]]:
    """(page in colour, dots per inch it was drawn at; None for a picture, which stays as it is)."""
    if source.suffix.lower() != ".pdf":
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("the picture cannot be opened")
        yield image, None
        return
    pdf = pdfium.PdfDocument(data)
    for page in pdf:
        dpi = 300 if _scan_dpi(page) >= 295 else 200
        image = page.render(scale=dpi / 72).to_numpy()
        yield (image[:, :, :3].copy() if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)), dpi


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


def save(source: Path, out: Path, settings: Settings) -> list[dict[str, Any]]:
    """Write every page of one file. Returns what the JSON files say."""
    data = source.read_bytes()
    sha, done = hashlib.sha256(data).hexdigest(), []
    for number, (page, dpi) in enumerate(pages(source, data), 1):
        grey, tone = normalize(page, settings)
        turn, certain, words = upright(grey)
        name = f"{source.stem}-{sha[:8]}-p{number}"  # two files may have the same name
        files = {"normalized": (f"{name}-normalized.png", grey), "colour": (f"{name}-colour.png", page)}
        for file, image in files.values():
            if not cv2.imwrite(str(out / file), np.rot90(image, -turn // 90)):
                raise OSError(f"cannot write {out / file}")
        facts = {"source": source.name, "sha256": sha, "page": number, "dpi": dpi, "settings": asdict(settings), **asdict(tone),
                 "turned_clockwise": turn, "way_up_certain": certain, "words_read": words, **{k: f for k, (f, _) in files.items()}}
        (out / f"{name}.json").write_text(json.dumps(facts, indent=1) + "\n")
        done.append(facts)
    return done


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.normalizer", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--k", type=float, default=Settings.k)
    parser.add_argument("--gamma", type=float, default=Settings.gamma)
    parser.add_argument("--channel", choices=("max", "gray", "min"), default=Settings.channel)
    a = parser.parse_args()
    settings = Settings(a.k, a.gamma, a.channel)
    files = [f for s in a.sources for f in (sorted(s.iterdir()) if s.is_dir() else [s]) if s.is_file() or f.suffix.lower() in TYPES]
    if any(f.parent.resolve() == a.out.resolve() for f in files):
        parser.error("--out must be another folder than the originals")
    a.out.mkdir(parents=True, exist_ok=True)
    problems = 0 if files else 1
    for f in files:
        try:
            if f.suffix.lower() not in TYPES:
                raise ValueError("not a PDF, PNG or JPG")
            for p in save(f, a.out, settings):
                problems += not p["way_up_certain"]
                print(f"{f} page {p['page']}: sigma {p['sigma']:.4f}, b {p['b']:.3f}, w {p['w']:.3f}, turned {p['turned_clockwise']}"
                      + ("" if p["way_up_certain"] else "  CHECK: cannot tell which way up it is"))
        except (OSError, ValueError, RuntimeError, cv2.error) as e:
            problems += 1
            print(f"{f}: FAILED: {e}", file=sys.stderr)
    return 2 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
