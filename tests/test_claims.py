"""Claims, trust and flags."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
import pytest
from crowd_kit import (
    CLOSE_UP,
    PHOTO,
    ROW,
    SITE,
    Phone,
    ask,
    clean,
    form,
    known_items,
    move,
    number,
    one,
    report,
    result,
    sql,
    state,
    version,
)
from fastapi.testclient import TestClient
from staff_kit import Person

from app import settle, storage
from app.auth import cookie_sha
from app.db import Row, tx
from app.main import app

__all__ = ["clean"]


def test_asking_again_returns_the_same_claim() -> None:
    ask(form())
    ask(form())
    p = Phone()
    with ThreadPoolExecutor(4) as pool:
        ids = {r["claim_id"] for r in pool.map(lambda _: p.next(), range(4))}
    assert len(ids) == 1


def test_a_helper_cannot_choose() -> None:
    wanted = [ask(form()) for _ in range(8)]
    got = set()
    for _ in range(6):
        p = Phone()
        p.web.post(f"/tasks/next?task_id={wanted[0]}&version_id=x", json={"task_id": wanted[0], "field": "total"})
        got.add(one("SELECT task_id FROM claims WHERE helper_id = %s", p.id))
    assert len(got) > 1
    other = Phone().next()
    assert Phone().answer(other).status_code == 404
    assert Phone().web.post(f"/claims/{other['claim_id']}/skip").status_code == 404


def test_expired_claims_go_to_someone_else() -> None:
    ask(form())
    slow = [Phone() for _ in range(3)]
    claims = [p.next() for p in slow]
    assert Phone().next() is None
    sql("UPDATE claims SET expires_at = now() - interval '1 second' WHERE id = %s", claims[0]["claim_id"])
    assert slow[0].answer(claims[0]).json()["code"] == "claim_expired"
    assert Phone().next()
    assert slow[0].next() is None  # all places are taken again


def test_answering_twice_changes_nothing() -> None:
    t = ask(form())
    p = Phone()
    claim = p.next()
    assert p.answer(claim).json() == p.answer(claim).json() == {"received": True}
    assert p.answer(claim, "99").json()["code"] == "already_answered"
    assert one("SELECT count(*) FROM claims WHERE task_id = %s AND counts", t) == 1


@pytest.mark.parametrize("change", ["replaced", "read_again"])
def test_late_answers_change_nothing(change: str) -> None:
    v = form()
    t = ask(v)
    Phone().do()
    Phone().do()
    p = Phone()
    claim = p.next()
    if change == "replaced":
        version(one("SELECT form_id FROM form_versions WHERE id = %s", v), f"newer {v}".encode())
    else:
        with tx() as c:
            settle.reprocess(c, v, "test")
    reply = p.answer(claim)
    assert (reply.status_code, reply.json()["code"]) == (409, "form_replaced")
    assert (state(t), result(v)) == ("cancelled", None)
    kept = sql("SELECT state::text, counts, answer FROM claims WHERE id = %s", claim["claim_id"])[0]
    assert (kept["state"], kept["counts"], kept["answer"]["candidate_1"]["value"]) == ("not_needed", False, 45)


def test_bad_input_is_refused() -> None:
    ask(form())
    p = Phone()
    claim = p.next()
    body: Row
    for body in ({"mark": "written", "as_written": "abc"}, {"mark": "written", "as_written": "-"}, {"mark": "written"},
                 {"mark": "blank", "as_written": "4"}, {"mark": "nonsense"}, {"as_written": "4"}, {"mark": "written", "as_written": "٤٥"},
                 {"mark": "written", "as_written": "1234567890"}, {"fields": {}}):
        assert p.web.post(f"/claims/{claim['claim_id']}/answer", json=body).status_code == 422, body


def test_replies_and_pictures_leak_nothing() -> None:
    v = version(one("SELECT form_id FROM form_versions WHERE id = %s", form()), PHOTO + str(next(number)).encode())
    t = ask(v)
    known_items(1)
    p, new = Phone(), Phone(trusted=False)
    real, known = p.next(), new.next()
    assert one("SELECT reason FROM tasks JOIN claims ON task_id = tasks.id WHERE claims.id = %s", known["claim_id"]) == "known"
    assert real.keys() == known.keys() == {"claim_id", "kind", "question", "row_label", "close_up_url", "whole_row_url",
                                                "whole_form_url", "expires_at", "election"}
    assert real["question"] == known["question"]
    text = json.dumps(real)
    assert v not in text and t not in text and "ses_" not in text
    stranger = TestClient(app, base_url=SITE)
    published = set(sql("SELECT sha256 FROM form_versions WHERE id = %s", v)[0].values()) | {hashlib.sha256(x).hexdigest() for x in (CLOSE_UP, ROW)}
    for url, shape in ((real["close_up_url"], (60, 400)), (real["whole_row_url"], (70, 900)), (real["whole_form_url"], (800, 600))):
        shown = stranger.get(url)
        assert shown.headers["content-type"] == "image/jpeg" and "no-store" in shown.headers["cache-control"]
        assert hashlib.sha256(shown.content).hexdigest() not in published  # a script cannot look the file up
        seen = cv2.imdecode(np.frombuffer(shown.content, np.uint8), cv2.IMREAD_COLOR)
        assert seen is not None
        assert all(0 < got - was <= 24 for got, was in zip(seen.shape, shape, strict=False))
    assert stranger.get(real["whole_form_url"].split("token=")[0] + "token=img_x").status_code == 404
    assert p.answer(real).json() == new.answer(known, "7").json()
    for url in (real["close_up_url"], real["whole_row_url"], real["whole_form_url"]):
        assert stranger.get(url).status_code == 404  # the claim is over


def test_nobody_checks_a_form_they_reported() -> None:
    v = form()
    p, reviewer = Phone(), Person()
    for web in (p.web, reviewer.web):  # reported before starting to help, so with the other cookie
        web.cookies.set("reporter", "me")
    t = ask(v, reason="report")
    sql("INSERT INTO reports (version_id, problem, field, reporter_sha, task_id, network_sha) VALUES (%s, 'wrong_number', 'candidate_1', %s, %s, 'n')",
        v, cookie_sha("me"), t)
    assert p.next() is None
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    assert reviewer.web.post("/reviews/next").status_code == 204
    assert Person().web.post("/reviews/next").json() == {"id": t}


def test_a_pdf_form_is_shown_as_a_picture() -> None:
    v = form()
    ask(v)
    digest, key = storage.put_original(b"%PDF-" + v.encode(), "application/pdf")
    row = sql("""INSERT INTO form_versions (sha256, storage_key, media_type, bytes, source_url, fetched_at, prep, form_id)
                 SELECT %s, %s, 'application/pdf', 1, 'u', now(), '{"page": "crops/test.png"}', form_id
                 FROM form_versions WHERE id = %s RETURNING id, form_id""", digest, key, v)[0]
    with tx() as c:
        settle.make_current(c, row["form_id"], row["id"])
    ask(row["id"])
    shown = TestClient(app, base_url=SITE).get(Phone().next()["whole_form_url"])
    assert (shown.status_code, shown.headers["content-type"]) == (200, "image/jpeg")


def test_answers_count_only_after_the_known_items() -> None:
    known_items(5)
    t = ask(form())
    p = Phone(trusted=False)
    for _ in range(5):
        assert one("SELECT count(*) FROM claims WHERE task_id = %s", t) == 0
        p.do("07")
    assert one("SELECT trusted FROM helpers WHERE id = %s", p.id)
    p.do()
    assert one("SELECT counts FROM claims WHERE task_id = %s", t)


def test_failing_known_items_ends_trust_and_discounts_open_answers() -> None:
    t = ask(form())
    p = Phone()
    p.do()
    known_items(10)
    sql("UPDATE helpers SET known_right = 0 WHERE id = %s", p.id)
    for text in ("7", "8", "8", "7", "7"):
        p.do(text)
    assert not one("SELECT trusted FROM helpers WHERE id = %s", p.id)
    assert not one("SELECT counts FROM claims WHERE task_id = %s", t)


def test_without_known_items_nothing_counts() -> None:
    v = form()
    ask(v)
    for _ in range(5):
        Phone(trusted=False).do()
    assert result(v) is None


def test_two_close_up_flags_open_a_whole_form_task() -> None:
    v = form()
    t = ask(v, reason="report")
    report(v, t, "wrong_number", "candidate_1")
    a, b = Phone(), Phone()
    a.flag(a.next(), "wrong_row")
    assert state(t) == "open"
    b.flag(b.next(), "bad_close_up")
    assert state(t) == "cancelled"
    whole = sql("SELECT * FROM tasks WHERE version_id = %s AND kind = 'whole_form'", v)[0]
    assert (whole["state"], whole["reason"]) == ("open", "report")
    assert one("SELECT task_id FROM reports WHERE version_id = %s", v) == whole["id"]  # the mark follows


def test_other_flags_go_to_a_reviewer_and_never_touch_the_votes() -> None:
    v = form()
    t = ask(v)
    for problem in ("wrong_form", "wrong_row"):
        p = Phone()
        p.flag(p.next(), problem)
    assert state(t) == "reviewer"
    assert one("SELECT current_version_id FROM forms JOIN form_versions v ON v.form_id = forms.id WHERE v.id = %s", v) == v


def test_flags_that_do_not_count_change_nothing_and_free_the_place() -> None:
    v = form()
    t = ask(v)
    for _ in range(5):
        p = Phone(trusted=False)
        p.flag(p.next(), "wrong_form")
    for _ in range(5):  # each took the task elsewhere, and flags it from the same network
        p = Phone()
        claim = p.next()
        move(p, "10.205.0.1")
        p.flag(claim, "wrong_form")
        p.flag(claim, "wrong_form")
    assert state(t) == "open"
    for _ in range(3):
        Phone().do()
    assert result(v)
