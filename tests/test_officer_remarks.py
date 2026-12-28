# ruff: noqa: F401, F811
"""The officer's remarks: they never touch a vote, and nobody sees them while a number is still being asked about."""
import csv
import io
import json
from typing import Any

import pytest
from public_site import (
    Site,
    account,
    auth,
    form_of,
    fresh_answers,
    open_site,
    our_address,
    people,
    roomy_limits,
    site,
    val,
    web,
)
from staff_kit import SITE, Person, only_open
from worker_kit import (
    GOOD,
    NUMBERS,
    ONE,
    STRONG,
    TWO,
    Context,
    Models,
    Place,
    both_steps,
    clean_settings,
    costs,
    escalate,
    jobs,
    models,
    one,
    place,
    set_,
    shown,
    state,
)

from app import settle
from app.config import settings
from app.db import tx
from app.settling.asking import open_task
from app.settling.readings import _agreeing_readings
from app.workers import officer_remarks
from app.workers.steps import NotNow

SAID = {"mark": "written", "text": "THE WERE [crossed out: TWO] THREE REJECTED VOTES"}
NASTY = '=HYPERLINK("x") <script>alert(1)</script>'


def later(version: str) -> list[Any]:
    with tx() as c:
        return c.execute("""SELECT queue_name, priority FROM procrastinate_jobs WHERE task_name = 'officer_remarks'
                            AND args->>'version_id' = %s""", (version,)).fetchall()


def read(version: str, models: Models, answer: Any = SAID) -> None:
    models.answers[officer_remarks.READER.name] = [answer]
    officer_remarks.step(version, 1)


def everything(version: str) -> Any:
    """All that says what the votes are."""
    with tx() as c:
        return [c.execute(sql, (version,)).fetchall() for sql in (
            "SELECT * FROM field_results WHERE version_id = %s ORDER BY field", "SELECT * FROM tasks WHERE version_id = %s ORDER BY id",
            "SELECT votes_status, flags, prep, generation FROM form_versions WHERE id = %s")]


@pytest.mark.parametrize("answer", [SAID, {"mark": "written", "text": "candidate_1: 999"}, {"mark": "blank", "text": "60"}, "no JSON"])
def test_a_vote_is_never_touched(place: Place, models: Models, answer: Any) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    assert not later(version)
    both_steps(version)
    assert [(j["queue_name"], j["priority"]) for j in later(version)] == [("second_pass", -10)]
    before, asked = everything(version), len(models.asked)
    read(version, models, answer)
    officer_remarks.step(version, 1)
    assert everything(version) == before and len(models.asked) == asked + 1, "bought once, also when it cannot be used"
    assert shown(models.asked[-1]) == ["page"]


def test_it_is_no_evidence_for_a_vote(place: Place, models: Models) -> None:
    """Also when a reading of this kind held numbers, the look at a doubtful form would not see it."""
    version = escalate(place, models, GOOD | {"rejected": "8"}, GOOD | {"rejected": "5"}, GOOD | {"rejected": "?"})
    assert later(version), "with people is far enough"
    read(version, models)
    with tx() as c:
        row = one(c, "SELECT id FROM readings WHERE version_id = %s AND pass = 'remarks'", version)
        c.execute("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, 'rejected', '3', 3, 'written')", (row["id"],))
        v = settle.lock_version(c, version)
        assert v
        with pytest.raises(ValueError, match="no two different models"):
            _agreeing_readings(c, v, {"rejected": val(3)})
    assert state(version)[2] == {"rejected"}


def test_money_is_kept_for_votes(place: Place, models: Models, clean_settings: None) -> None:
    version = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD]}
    both_steps(version)
    set_("ai_daily_limit_usd", 0.02)
    with pytest.raises(NotNow):  # a pause of all AI would stop the votes too
        read(version, models)
    officer_remarks.officer_remarks.func(Context, version, 1)  # type: ignore[arg-type]
    with tx() as c:
        assert not c.execute("SELECT 1 FROM settings WHERE key = 'ai_paused' AND (value->>'until')::timestamptz > now()").fetchone()
    set_("ai_daily_limit_usd", 25)
    read(version, models)
    assert len(costs(version)) == 3


def with_remarks(site: Site, code: str = "", answer: Any = SAID) -> str:
    version = site.settled(code) if code else site.settled()
    with tx() as c:
        r = one(c, """INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
                      VALUES (%s, 1, 'remarks', 'm', 'p', 'i', '{}') RETURNING id""", version)
        for field, v in officer_remarks.parse(answer).items():
            c.execute("INSERT INTO reading_values (reading_id, field, as_written, mark) VALUES (%s, %s, %s, %s)", (r["id"], field, v.as_written, v.mark))
    officer_remarks.keep(officer_remarks.load(version, 1, settle.COUNTED))  # type: ignore[arg-type]
    return version


def public_text(site: Site, version: str) -> str:
    form = form_of(version)
    page = site.web.get(site.form(version)["address"]).text
    sheet = site.web.get(f"/exports/{site.id}.csv").text
    log = json.dumps([r for r in site.web.get("/audit?limit=1000").json()["items"] if version in json.dumps(r)])
    return page + sheet + log + json.dumps([site.form(version), site.web.get(f"/forms/{form}/history").json()])


def test_hidden_while_a_number_is_in_doubt(open_site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    version = with_remarks(open_site)
    assert public_text(open_site, version).count("THREE REJECTED VOTES") >= 4
    with tx() as c:
        task = open_task(c, version, "number", "rejected", "audit")
    assert "THREE REJECTED VOTES" in public_text(open_site, version), "a random check asks for a number that is already public"
    monkeypatch.setattr(settings, "site_url", SITE)
    person = Person()
    person.sign_in()
    find = f"/staff/remarks?word=three%20rejected&election={open_site.id}"
    with tx() as c:
        c.execute("UPDATE tasks SET state = 'cancelled' WHERE state = 'reviewer'")  # left by other tests
        c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s", (task,))
    assert open_site.form(version)["tallied"] and "THREE" not in public_text(open_site, version)
    only_open(version)
    case = person.web.post("/reviews/next").json()["id"]
    assert case == task and "THREE" not in person.web.get(f"/reviews/{case}").text
    assert person.web.get(find).json()["items"] == [] and open_site.web.get(find).status_code == 401
    with tx() as c:
        c.execute("UPDATE tasks SET state = 'cancelled' WHERE id = %s", (task,))
    assert [x["remarks"]["text"] for x in person.web.get(find).json()["items"]] == [SAID["text"]]


def test_a_replaced_file_keeps_its_own(open_site: Site) -> None:
    old = with_remarks(open_site)
    new = open_site.version(open_site.upload(minutes=5))
    assert new != old and open_site.form(new)["remarks"] is None
    assert "THREE" not in public_text(open_site, new), "the new file may say the same, and it is still being read"
    with tx() as c:
        assert one(c, """SELECT as_written AS t FROM reading_values x JOIN readings r ON r.id = x.reading_id
                         WHERE r.version_id = %s AND r.pass = 'remarks'""", old)["t"] == SAID["text"]


def test_text_from_a_photo_is_only_text(open_site: Site) -> None:
    version = with_remarks(open_site, answer={"mark": "written", "text": NASTY + " 0712345678"})
    page = open_site.web.get(open_site.form(version)["address"]).text
    assert "<script>alert" not in page and "&lt;script&gt;alert" in page
    row = next(r for r in csv.DictReader(io.StringIO(open_site.web.get(f"/exports/{open_site.id}.csv").text)) if r["version_id"] == version)
    assert (row["officer_remarks"], row["officer_remarks_mark"]) == ("'" + NASTY + " [left out]", "written")


def test_nothing_written_and_not_read_are_different(open_site: Site) -> None:
    version = open_site.settled()
    assert open_site.form(version)["remarks"] is None and "remarks" not in open_site.web.get(open_site.form(version)["address"]).text.lower()
    version = with_remarks(open_site, "004019009403101", answer={"mark": "blank", "text": ""})
    assert open_site.form(version)["remarks"]["mark"] == "blank"
    assert "No remarks written" in open_site.web.get(open_site.form(version)["address"]).text
