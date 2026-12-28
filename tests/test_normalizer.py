"""Making faint writing legible (app/normalizer.py), and showing it to the cheaper models before a dearer one is asked."""
from typing import Any

import cv2
import numpy as np
from worker_kit import GOOD, NUMBERS, ONE, STRONG, TWO, Models, Place, models, place, shown, state

from app import storage
from app.db import tx
from app.normalizer import Settings, normalize
from app.workers import first_pass, images, second_pass

__all__ = ["models", "place"]
WRONG = GOOD | {"candidate_1": "80"}


def paper() -> Any:
    """A page with a green pattern, a shadow over one half, and one faint pencil stroke at (1000, 900)."""
    page = np.full((1400, 1100, 3), 250, np.uint8)
    for y in range(0, 1400, 14):
        cv2.line(page, (0, y), (1100, y + 40), (200, 250, 205), 3)
    cv2.line(page, (1000, 880), (1000, 940), (188, 188, 188), 4)
    return (page * np.linspace(1, 0.45, 1100)[None, :, None]).astype(np.uint8)


def test_faint_pencil_stays_and_pattern_and_shadow_go() -> None:
    grey, tone = normalize(paper(), Settings())
    assert grey.shape == (2800, 2200) and 0.60 <= tone.w <= 0.98 and tone.b <= tone.w - 0.20
    assert grey[1820, 1990:2010].min() < 190, "the pencil stroke"
    assert np.median(grey[2000:2600, 100:900]) == 255 and np.median(grey[2000:2600, 1300:2100]) == 255


def hard(place: Place, **prep: Any) -> str:
    key = "derived/test/faint.jpg"
    storage.put(key, images.jpeg(paper()), "image/jpeg")
    return place.ready(**{"table": key} | prep)


def test_the_cheaper_models_see_the_normalized_picture_before_a_dearer_one_is_asked(place: Place, models: Models) -> None:
    version = hard(place)
    models.answers = {ONE: [WRONG, WRONG, GOOD], TWO: [GOOD, GOOD, GOOD], STRONG: ["never asked"]}
    for _ in range(3):
        first_pass.step(version, 1)
    assert state(version) == ("ai_agreed", NUMBERS, set())
    assert [b["model"] for b in models.asked].count(STRONG) == 0 and [len(shown(b)) for b in models.asked[-2:]] == [2, 2]
    with tx() as c:
        pictures = c.execute("""SELECT DISTINCT r.raw->>'picture' AS p FROM field_results f JOIN readings r ON r.id = ANY(f.reading_ids)
                                WHERE f.version_id = %s""", (version,)).fetchall()
    assert [r["p"] for r in pictures] == ["normalized"]


def test_the_dearer_model_comes_only_after_that(place: Place, models: Models) -> None:
    version = hard(place)
    models.answers = {ONE: [WRONG], TWO: [GOOD], STRONG: [GOOD]}
    first_pass.step(version, 1)
    first_pass.step(version, 1)
    assert state(version)[0] == "preprocessed" and len(models.asked) == 4
    first_pass.step(version, 1)
    assert state(version)[0] == "escalated" and len(models.asked) == 6
    second_pass.step(version, 1)
    assert state(version)[0] == "ai_agreed" and models.asked[-1]["model"] == STRONG


def test_a_wrong_sum_on_the_paper_is_not_read_again(place: Place, models: Models) -> None:
    version = hard(place, ink_at_border=[])
    slip = GOOD | {"candidate_2": "040", "total": "101", "valid": "101"}
    models.answers = {ONE: [slip], TWO: [slip]}
    first_pass.step(version, 1)
    first_pass.step(version, 1)
    assert state(version)[0] == "escalated" and len(models.asked) == 4
