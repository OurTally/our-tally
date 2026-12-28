"""Straightening and normalizing pictures that cannot be taken again (app/rescue.py). Nothing may be refused, cropped or lost."""
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from app.normalizer import Settings
from app.rescue import save

W, H = 1240, 1754
MARKS = [(150, 480), (1090, 480), (1090, 1000), (150, 1640), (1090, 1640), (620, 1300)]  # one near each corner: none may be cropped


def form(pencil: int = 60) -> Any:
    page = np.full((H, W, 3), 246, np.uint8)
    lines = ["DECLARATION OF ELECTION RESULTS", "Name of polling station and constituency", "Total number registered voters", "Presiding officer signature",
             "Number votes obtained each candidate", "Rejected ballot papers disputed"]
    for i, text in enumerate(lines):
        cv2.putText(page, text, (110, 110 + 55 * i), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (30, 30, 30), 2, cv2.LINE_AA)
    for y in range(440, 1700, 70):
        cv2.line(page, (100, y), (W - 100, y), (40, 40, 40), 2)
    for x in range(100, W - 90, 130):
        cv2.line(page, (x, 440), (x, 1700), (40, 40, 40), 2)
    for x, y in MARKS:
        cv2.line(page, (x - 12, y + 12), (x + 12, y - 12), (pencil, pencil, pencil), 4, cv2.LINE_AA)
    return page


def photo(page: Any, corners: Any, size: tuple[int, int] = (1700, 2200), ground: int = 70) -> tuple[Any, Any]:
    m = cv2.getPerspectiveTransform(np.array([[0, 0], [W, 0], [W, H], [0, H]], np.float32), np.array(corners, np.float32))
    return cv2.warpPerspective(page, m, size, flags=cv2.INTER_AREA, borderValue=(ground, ground, ground)), m


def run(tmp_path: Path, image: Any, name: str = "a.png") -> tuple[dict[str, Any], Path]:
    out = tmp_path / "out"
    out.mkdir()
    assert cv2.imwrite(str(tmp_path / name), image)
    before = (tmp_path / name).read_bytes()
    (facts,) = save(tmp_path / name, out, Settings())
    assert (tmp_path / name).read_bytes() == before
    assert all((out / f).stat().st_size for f in facts["files"].values()) and {"colour", "normalized"} <= set(facts["files"])
    colour, grey = cv2.imread(str(out / facts["files"]["colour"])), cv2.imread(str(out / facts["files"]["normalized"]), cv2.IMREAD_UNCHANGED)
    assert grey.shape == (2 * colour.shape[0], 2 * colour.shape[1]) and ("review" in facts["files"]) == (facts["status"] == "review")
    return facts, out


def slashes(out: Path, facts: dict[str, Any]) -> int:
    """How many of the handwritten marks can be found in the normalized picture: slanted strokes that are no ruled line."""
    grey = cv2.imread(str(out / facts["files"]["normalized"]), cv2.IMREAD_GRAYSCALE)
    ink = (cv2.resize(grey, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA) < 200).astype(np.uint8)
    for kernel in (np.ones((1, 45), np.uint8), np.ones((45, 1), np.uint8)):
        ink[cv2.dilate(cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel), np.ones((3, 3), np.uint8)) > 0] = 0
    ink[: int(ink.shape[0] * 0.24)] = 0  # the print
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    return int(((stats[1:, 2] > 10) & (stats[1:, 2] < 60) & (stats[1:, 3] > 10) & (stats[1:, 3] < 60)).sum())


def test_flat_scan(tmp_path: Path) -> None:
    facts, out = run(tmp_path, form())
    assert (facts["status"], facts["method"], facts["turned_clockwise"], facts["reasons"]) == ("ok", "unchanged", 0, [])
    assert slashes(out, facts) >= 6


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_tilted_scan_any_way_up(tmp_path: Path, turn: int) -> None:
    m = cv2.getRotationMatrix2D((W / 2, H / 2), 4, 1)
    tilted = cv2.warpAffine(form(), m, (W, H), flags=cv2.INTER_AREA, borderValue=(246, 246, 246))
    facts, out = run(tmp_path, np.rot90(tilted, turn // 90))
    assert facts["status"] == "ok" and facts["turned_clockwise"] == turn and 3.8 < facts["tilt_before"] < 4.2 and facts["tilt_after"] <= 0.2
    assert slashes(out, facts) >= 6


def test_angled_photo(tmp_path: Path) -> None:
    facts, out = run(tmp_path, photo(form(), [(260, 200), (1450, 330), (1520, 1980), (180, 2040)])[0])
    assert facts["status"] == "ok" and facts["tilt_before"] > 1 and facts["tilt_after"] <= 0.2 and slashes(out, facts) >= 6


def test_a_page_with_uneven_light_is_not_cropped_to_the_bright_part(tmp_path: Path) -> None:
    picture = photo(form(), [(260, 200), (1450, 330), (1520, 1980), (180, 2040)])[0]
    dark = (picture * np.linspace(1, 0.4, picture.shape[0])[:, None, None]).astype(np.uint8)
    facts, out = run(tmp_path, dark)
    assert slashes(out, facts) >= 6 and facts["words_read"] >= 8


def test_cut_off_page_is_kept_whole_and_goes_to_review(tmp_path: Path) -> None:
    picture = photo(form(), [(260, 200), (1450, 330), (1520, 1980), (180, 2040)])[0][:, 420:]
    facts, _ = run(tmp_path, picture)
    assert facts["status"] == "review" and any("run off the picture" in r for r in facts["reasons"]) and facts["method"] != "corners"
    assert facts["tilt_after"] < facts["tilt_before"]


def test_faint_pencil_in_shadow(tmp_path: Path) -> None:
    shaded = (form(pencil=195) * np.linspace(1, 0.5, W)[None, :, None]).astype(np.uint8)
    facts, out = run(tmp_path, shaded)
    assert slashes(out, facts) >= 6


def test_blank_page_and_blurred_page_go_to_review(tmp_path: Path) -> None:
    (tmp_path / "1").mkdir()
    (tmp_path / "2").mkdir()
    facts, _ = run(tmp_path / "1", np.full((H, W, 3), 240, np.uint8))
    assert (facts["status"], facts["method"], facts["tilt_before"]) == ("review", "unchanged", None)
    facts, _ = run(tmp_path / "2", cv2.GaussianBlur(form(), (0, 0), 5))
    assert facts["status"] == "review" and facts["unreadable"] and "k0.4" in facts["files"]


def test_exif_turn_is_used(tmp_path: Path) -> None:
    jpeg = cv2.imencode(".jpg", np.rot90(form(), 1))[1].tobytes()  # lies on its side, and the tag says: turn 90 degrees
    exif = b"Exif\0\0MM\0*\0\0\0\x08\0\x01\x01\x12\0\x03\0\0\0\x01\0\x06\0\0\0\0\0\0"
    (tmp_path / "a.jpg").write_bytes(jpeg[:2] + b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif + jpeg[2:])
    (tmp_path / "out").mkdir()
    (facts,) = save(tmp_path / "a.jpg", tmp_path / "out", Settings())
    assert facts["turned_clockwise"] == 0 and facts["status"] == "ok"


def test_broken_files_get_a_record_and_do_not_stop_the_others(tmp_path: Path) -> None:
    source, out = tmp_path / "in", tmp_path / "out"
    source.mkdir()
    whole = cv2.imencode(".jpg", form())[1].tobytes()
    (source / "half.jpg").write_bytes(whole[: len(whole) // 2])
    png = cv2.imencode(".png", form())[1].tobytes()
    (source / "half2.png").write_bytes(png[: len(png) // 2])
    (source / "empty.png").write_bytes(b"")
    (source / "broken.pdf").write_bytes(b"%PDF-1.4 nothing")
    command = [sys.executable, "-m", "app.rescue", str(source), "--out"]
    done = subprocess.run([*command, str(out)], capture_output=True, text=True, check=False)
    records = {r["source"]: r for r in (json.loads(p.read_text()) for p in out.glob("*.json"))}
    assert done.returncode == 2 and set(records) == {"half.jpg", "half2.png", "empty.png", "broken.pdf"}
    assert all(r["status"] == "review" and r["reasons"] for r in records.values()) and all(
        "colour" in records[f]["files"] and "damaged" in records[f]["reasons"][0] for f in ("half.jpg", "half2.png"))
    refused = subprocess.run([*command, str(source)], capture_output=True, text=True, check=False)
    assert refused.returncode == 2 and "another folder" in refused.stderr
