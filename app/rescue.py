"""Straighten and normalize scans and phone photos of forms. They cannot be taken again, so nothing is ever refused: every page
comes out as well as it can, with status "ok" or "review" and the reasons.

    uv run python -m app.rescue FILE_OR_FOLDER... --out FOLDER [--k 0.8] [--gamma 2.5] [--channel max]

For every page of a PDF, PNG or JPG:
  NAME-p1-colour.png       the whole page, straight and upright, in its own colours. They show different inks
  NAME-p1-normalized.png   the same in grey, twice as large, with an even white background
  NAME-p1-k0.4.png ...     only when it is still hard to read: four other treatments
  NAME-p1-review.jpg       only for "review": the original beside the results, for a person
  NAME-p1.json             the record
The original is never changed. The pictures show the agents' ID and phone numbers: cover those before sharing one.
Exit code 2 when a page needs a person."""
import argparse
import hashlib
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pypdfium2 as pdfium

from app import page_checks
from app.normalizer import Image, Settings, flatten, normalize, tone
from app.open_page import TYPES, pages
from app.straightener import LEVEL, straighten


def variants(page: Image, settings: Settings) -> dict[str, Image]:
    """Other treatments of a page that is still hard to read."""
    contrast = cv2.createCLAHE(clipLimit=3, tileGridSize=(8, 8)).apply(cv2.cvtColor(page, cv2.COLOR_BGR2GRAY))
    even = flatten(page, settings.channel)
    return {"k0.4": tone(even, replace(settings, k=0.4))[0], "gamma3.5": tone(even, replace(settings, gamma=3.5))[0],
            "gray": normalize(page, replace(settings, channel="gray"))[0], "clahe": contrast}


def rescue(original: Image, settings: Settings) -> tuple[dict[str, Image], dict[str, Any]]:
    """The pictures of one page, and its record."""
    straight = straighten(original)
    grey, figures = normalize(straight.page, settings)
    turn, certain, words = page_checks.upright(grey)
    colour, sheet, grey = (np.ascontiguousarray(np.rot90(x, -turn // 90)) for x in (straight.page, straight.sheet, grey))
    lost, unreadable = page_checks.lost_marks(colour, sheet, grey), page_checks.unreadable(colour, sheet)
    reasons = [text for wrong, text in (
        (straight.after is None, "the tilt could not be measured"),
        (straight.after is not None and straight.after > LEVEL, f"still tilted or bent by {straight.after or 0:.2f} degrees"),
        (not certain, "it is not clear which way up the page is"),
        (straight.cut_off, "lines of the form run off the picture: part of the page may be missing"),
        (lost > 0, f"{lost} faint marks are hard to see in the normalized picture: use the colour one"),
        (bool(unreadable), "some areas cannot be read, see unreadable"),
    ) if wrong]
    pictures = {"colour": colour, "normalized": grey}
    if lost or unreadable or words[turn] < page_checks.CLEAR:
        pictures |= variants(colour, settings)
    record = {"method": straight.method, "tilt_before": straight.before, "tilt_after": straight.after, "turned_clockwise": turn,
              **asdict(settings), **asdict(figures), "status": "review" if reasons else "ok", "reasons": reasons, "unreadable": unreadable,
              "words_read": words[turn]}
    return pictures, record


def save(source: Path, out: Path, settings: Settings) -> list[dict[str, Any]]:
    """Write every page of one file, and a record even for a file that cannot be opened."""
    data = source.read_bytes()
    sha, done = hashlib.sha256(data).hexdigest(), list[dict[str, Any]]()
    start = f"{source.stem}-{sha[:8]}"  # two files may have the same name
    facts = {"source": source.name, "sha256": sha}
    try:
        for number, (page, dpi, whole) in enumerate(pages(source, data), 1):
            name = f"{start}-p{number}"
            pictures, record = rescue(page, settings)
            if not whole:
                record |= {"status": "review", "reasons": ["the file is damaged: a part of the page may be missing", *record["reasons"]]}
            files = {what: f"{name}-{what}.png" for what in pictures}
            for what, file in files.items():
                _write(out / file, pictures[what])
            if record["status"] == "review":
                files["review"] = f"{name}-review.jpg"
                _write(out / files["review"], side_by_side(page, pictures["colour"], pictures["normalized"]))
            done.append(facts | {"page": number, "dpi": dpi} | record | {"files": files})
            (out / f"{name}.json").write_text(json.dumps(done[-1], indent=1) + "\n")
    except (ValueError, pdfium.PdfiumError) as e:
        done.append(facts | {"page": len(done) + 1, "status": "review", "reasons": [f"nothing more can be read from this file: {e}"], "files": {}})
        (out / f"{start}-p{len(done)}.json").write_text(json.dumps(done[-1], indent=1) + "\n")
    return done


def _write(path: Path, image: Image) -> None:
    if not cv2.imwrite(str(path), image):
        raise OSError(f"cannot write {path}")


def side_by_side(*pictures: Image) -> Image:
    tall = 1600
    return np.hstack([cv2.resize(p if p.ndim == 3 else cv2.cvtColor(p, cv2.COLOR_GRAY2BGR), (max(1, round(p.shape[1] * tall / p.shape[0])), tall),
                                 interpolation=cv2.INTER_AREA) for p in pictures])


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.rescue", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--k", type=float, default=Settings.k)
    parser.add_argument("--gamma", type=float, default=Settings.gamma)
    parser.add_argument("--channel", choices=("max", "gray", "min"), default=Settings.channel)
    a = parser.parse_args()
    settings = Settings(a.k, a.gamma, a.channel)
    files = [f for s in a.sources for f in (sorted(x for x in s.iterdir() if x.suffix.lower() in TYPES) if s.is_dir() else [s])]
    if any(f.parent.resolve() == a.out.resolve() for f in files):
        parser.error("--out must be another folder than the originals")
    a.out.mkdir(parents=True, exist_ok=True)
    review = not files
    for f in files:
        for p in save(f, a.out, settings):
            review |= p["status"] == "review"
            print(f"{f} page {p['page']}: {p['status']}" + "".join(f"\n    {r}" for r in p["reasons"]))
    return 2 if review else 0


if __name__ == "__main__":
    sys.exit(main())
