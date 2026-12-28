"""Preparing a file: opening it, turning it, and what happens when that fails."""
import io
import subprocess
import uuid
from typing import Any

import cv2
import numpy as np
import pypdfium2 as pdfium
import pytest
from worker_kit import (
    TWO,
    Models,
    Place,
    jobs,
    models,
    new_version,
    one,
    place,
    state,
)

from app import settle, storage
from app.db import tx
from app.workers import form, images, ocr, preprocess, which_station

__all__ = ["models", "place"]


def test_a_file_that_is_not_a_picture_goes_to_people(place: Place) -> None:
    for data, kind in ((b"\xff\xd8\xffbroken", "image/jpeg"), (b"%PDF-broken", "application/pdf")):
        version = Place(["Ann One"]).version(data=data + uuid.uuid4().bytes, media_type=kind)
        preprocess.preprocess(version, 1)
        assert state(version) == ("needs_people", {}, {"whole_form"})


@pytest.mark.parametrize("matched", [True, False])
def test_an_old_job_cannot_touch_a_form_that_was_restarted(place: Place, monkeypatch: pytest.MonkeyPatch, matched: bool) -> None:
    with tx() as c:
        version = place.version() if matched else new_version(c)

    def restarted(*_: Any) -> Any:
        with tx() as c:
            settle.reprocess(c, version, "test")
        if matched:
            raise images.BadImage("old failure")
        return np.full((600, 600, 3), 255, np.uint8), 1

    monkeypatch.setattr(images, "open_page", restarted)
    preprocess.preprocess(version, 1)
    with tx() as c:
        assert one(c, "SELECT failed_reason AS r FROM form_versions WHERE id = %s", version)["r"] is None
    assert state(version) == ("received", {}, set())


def blank_pdf(width: float, height: float, pages: int = 1) -> bytes:
    pdf, out = pdfium.PdfDocument.new(), io.BytesIO()
    for _ in range(pages):
        pdf.new_page(width, height)
    pdf.save(out)
    return out.getvalue()


@pytest.mark.parametrize("size", [(1, 1), (20, 14000), (14000, 3), (595, 2600)])
def test_a_tiny_or_long_pdf_is_refused_before_ocr(size: tuple[int, int]) -> None:
    with pytest.raises(images.BadImage, match="too small|too long"):
        images.open_page(blank_pdf(*size), "application/pdf")


def test_a_file_with_more_pages_is_flagged(place: Place) -> None:
    version = place.version(data=blank_pdf(595, 842, 2), media_type="application/pdf")
    preprocess.preprocess(version, 1)
    with tx() as c:
        v = one(c, "SELECT flags, prep FROM form_versions WHERE id = %s", version)
    assert v["flags"] == ["several_pages"] and v["prep"]["pages"] == 2


def test_ocr_that_hangs_sends_the_file_to_people(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*_: Any, **__: Any) -> Any:
        raise subprocess.TimeoutExpired("tesseract", 1)

    monkeypatch.setattr(subprocess, "run", hang)
    version = place.version(data=images.jpeg(np.full((900, 700, 3), uuid.uuid4().int % 255, np.uint8)))
    preprocess.preprocess(version, 1)
    assert state(version) == ("needs_people", {}, {"whole_form"})


def test_words_printed_once_but_seen_twice_mean_two_forms() -> None:
    once = [ocr.Word(w, 100, 100 + 90 * i, 80, 20) for i, w in enumerate(("Declaration", "Comments", "OLIECH", "ALUOCH"))]
    beside = [ocr.Word(w.text, w.x + 900, w.y, w.w, w.h) for w in once]
    names = ["OLIECH DENNIS", "ALUOCH MUSA"]
    assert ocr.several_forms([*once, *beside], names, (1200, 1800)) and not ocr.several_forms(once, names, (1200, 900))
    agents = [ocr.Word(w, 100, 1000 + 20 * i, 80, 20) for i, w in enumerate(("OLIECH", "ALUOCH", "KOMORA"))]
    names += ["KOMORA JOEL", "ATHMAN ZENA", "BAHOLA FREDRICK", "JARHA DHIDHA"]
    assert not ocr.several_forms([*once, ocr.Word("KOMORA", 100, 500, 80, 20), *agents], names, (1200, 900))


@pytest.mark.parametrize(("line", "same"), [
    ("KILIMANI PRIMARY SCHOOL POLLING STATION 1 of 2", True), ("KILIMANI PRIMARY SCHOOL POLLING STATION 2 of 2", False),
    ("KILIMANI PRIMARY SCHOOL POLLING STATION 1 of 3", False), ("KILIMO PRIMARY SCHOOL POLLING STATION 1 of 2", False),
    ("KILIMANI SECONDARY SCHOOL POLLING STATION 1 of 2", False), ("KILIMANI PRIMARY SCHOOL", False),
])  # fmt: skip
def test_a_station_is_matched_only_by_its_whole_name_and_stream(line: str, same: bool) -> None:
    words = [ocr.Word(w, 10 + 60 * i, 100, 50, 12) for i, w in enumerate(["Name", "of", "Polling", "Station", *line.split()])]
    station = {"centre_name": "Kilimani Primary School", "stream": 1, "streams": 2}
    assert which_station.named(np.zeros((1400, 1000, 3), np.uint8), words, station) == same


def test_a_picture_with_too_many_pixels_is_refused() -> None:
    big = np.zeros((10100, 10100), np.uint8)
    for kind, media_type in ((".png", "image/png"), (".jpg", "image/jpeg")):
        with pytest.raises(images.BadImage, match="too large"):
            images.open_page(cv2.imencode(kind, big)[1].tobytes(), media_type)


def test_a_repeated_job_does_not_pay_again_for_the_turn(models: Models, place: Place) -> None:
    models.answers = {TWO: [{"turn": 90}]}
    loaded = form.load(place.version(), 1, ["received"])
    page = np.full((600, 600, 3), 200, np.uint8)
    assert loaded and [preprocess.ask_turn(loaded, page, 0) for _ in range(2)] == [90, 90]
    assert len(models.asked) == 1


def test_agents_ids_and_phone_numbers_are_never_kept() -> None:
    words = [ocr.Word("Code", 10, 50, 40, 10), ocr.Word("0712345678", 10, 800, 40, 10)]
    page = preprocess.Page(np.zeros((1000, 700, 3), np.uint8), words)
    assert preprocess.printed_heading(page) == "Code"


def test_a_page_with_no_tables_is_escalated(models: Models, place: Place) -> None:
    models.answers = {TWO: [{"turn": 90}]}
    noise = np.random.default_rng(uuid.uuid4().int % 2**32).integers(180, 255, (12, 9, 3), np.uint8)
    stains = cv2.resize(noise, (900, 1200), interpolation=cv2.INTER_CUBIC)  # speckles would keep OCR busy past its time limit
    version = place.version(data=images.jpeg(stains))
    preprocess.preprocess(version, 1)
    with tx() as c:
        prep = one(c, "SELECT prep FROM form_versions WHERE id = %s", version)["prep"]
    assert not prep["gate"] and prep["why"] and prep["crops"] == {} and prep["table"] is None
    assert images.open_page(storage.get(prep["page"]), "image/jpeg")[0].shape[:2] == (900, 1200)  # turned
    assert len(models.asked) == 1 and len(jobs(version, "first_pass")) == 1


def test_straightening_never_loses_a_corner_of_the_paper() -> None:
    page = np.full((900, 700, 3), 255, np.uint8)
    for x, y in ((0, 0), (680, 0), (0, 880), (680, 880)):
        page[y: y + 20, x: x + 20] = 0
    after = images.rotate(page, 3)
    parts = cv2.connectedComponentsWithStats((after[:, :, 0] < 128).astype(np.uint8))[2][1:]
    assert sum(area > 350 for *_, area in parts) == 4
