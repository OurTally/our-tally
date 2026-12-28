"""Preparing real forms. They are copied at run time from outside the repo; without them these tests are skipped."""
import pytest
from worker_kit import (
    BENCH,
    SCANS,
    WARD,
    Models,
    Place,
    models,
    new_version,
    one,
    place,
)

from app.db import tx
from app.workers import form_2017, images, ocr, preprocess
from app.workers.form import Form

__all__ = ["models", "place"]


needs_scans = pytest.mark.skipif(not SCANS, reason="set TEST_SCANS to a folder of by-election 36A PDFs")


@needs_scans
def test_a_real_scan_is_matched_to_its_station_and_cut_into_rows(models: Models) -> None:
    data = SCANS[0].read_bytes()
    place = Place(WARD, register=348)
    with tx() as c:
        c.execute("DELETE FROM costs")
        version = new_version(c, data, "application/pdf")
    preprocess.preprocess(version, 1)
    with tx() as c:
        v = one(c, """SELECT v.*, f.station_id FROM form_versions v JOIN forms f ON f.id = v.form_id AND f.current_version_id = v.id
                      WHERE v.id = %s""", version)
    prep = v["prep"]
    assert (v["station_id"], v["votes_status"], prep["gate"], prep["other_station"]) == (place.station, "preprocessed", True, False)
    assert prep["qr"] == place.code + "36" and prep["empty_boxes"] == [] and len(prep["crops"]) == 22
    assert not models.asked


@needs_scans
def test_a_scan_lying_on_its_side_is_turned() -> None:
    image, _ = images.open_page(SCANS[0].read_bytes(), "application/pdf")
    for degrees in (90, 180):
        page = images.straighten(images.turn(images.turn(image, degrees), 360 - degrees))
        assert page.shape == image.shape
    form = Form("v", 1, "received", "", "", "", None, {}, "36A", "", "", None,  # type: ignore[arg-type]
                        {f"candidate_{i}": n for i, n in enumerate(WARD, 1)}, [])
    assert preprocess.find(form, images.turn(image, 270)).why == ""


@pytest.mark.skipif(not (BENCH / "images/u2.jpg").exists(), reason="no 2017 photos here")
def test_a_2017_photo_is_matched_to_the_reference() -> None:
    known = (BENCH / "images/u2.jpg").read_bytes()
    image, _ = images.open_page((BENCH / "images/u5.jpg").read_bytes(), "image/jpeg")
    match = form_2017.match_reference(image, known)
    assert match is not None and not match[2]
    assert match[0].shape == images.open_page(known, "image/jpeg")[0].shape
    assert all(a >= b for a, b in zip(match[1].shape, image.shape, strict=True)), "turned upright without losing a corner"
    shift = form_2017.reference_shift(ocr.words(match[0], images.PHOTO), known)
    assert shift is not None and max(map(abs, shift)) < 60
