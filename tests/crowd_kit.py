"""What the tests about volunteers share: forms, tasks and phones, through the real API and database."""
import itertools
import json
import uuid
from collections.abc import Iterator
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from seat_kit import open_seats

from app import known, practice, settle, storage
from app.auth import cookie_sha
from app.config import settings
from app.db import Row, tx
from app.main import app
from app.settling.base import set_status

SITE = "https://testserver"

RUN = uuid.uuid4().hex[:8]  # published sets of an earlier run may still be in the storage
number = itertools.count(1)
CLOSE_UP = cv2.imencode(".png", np.full((60, 400, 3), 200, np.uint8))[1].tobytes()
ROW = cv2.imencode(".png", np.full((70, 900, 3), 180, np.uint8))[1].tobytes()
PHOTO = cv2.imencode(".jpg", np.full((800, 600, 3), 90, np.uint8))[1].tobytes()
DEFAULTS = {"answers_needed": '{"normal": 3, "close_or_disputed": 5}', "max_answers": "9", "flags_needed": "2",
            "new_helper_known_items": "5", "reviewers_needed": '{"normal": 1, "close_or_disputed": 2}', "uploads_on": "true"}


@pytest.fixture(autouse=True)
def clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # All 5 practice questions first, so that a test knows what comes next. tests/test_practice.py hides them, as the app does.
    monkeypatch.setattr(practice, "needed", lambda c, helper, wrong: 5)
    monkeypatch.setattr(practice, "due", lambda c, helper, real: practice.left(c, helper))
    monkeypatch.setattr(settings, "site_url", SITE)
    sql("UPDATE tasks SET state = 'cancelled' WHERE state IN ('open', 'reviewer')")
    sql("UPDATE claims SET state = 'expired' WHERE state = 'active'")
    sql("UPDATE helpers SET recheck_due = false WHERE recheck_due")
    sql("DELETE FROM rate_limits")
    for key, value in DEFAULTS.items():
        sql("UPDATE settings SET value = %s WHERE key = %s", value, key)
    yield


def sql(query: str, *args: Any) -> list[Row]:
    with tx() as c:
        done = c.execute(query, args or None)
        return done.fetchall() if done.description else []


def one(query: str, *args: Any) -> Any:
    return next(iter(sql(query, *args)[0].values()))


def form(opened: bool = True) -> str:
    """A station form that is ready for people, unless its seat is not open. Returns its version id."""
    n = next(number)
    e = f"people-{RUN}-{n}"
    with tx() as c:
        c.execute("INSERT INTO elections (id, name, held_on, status) VALUES (%s, 'Test', '2027-08-10', 'open')", (e,))
        areas: list[int] = []
        for kind in ("country", "county", "constituency", "ward"):
            row = c.execute("INSERT INTO areas (election_id, kind, code, name, parent_id) VALUES (%s, %s, %s, 'A', %s) RETURNING id",
                            (e, kind, "0001" if kind == "ward" else "001", areas[-1] if areas else None)).fetchone()
            assert row
            areas.append(row["id"])
        station = c.execute(
            """INSERT INTO stations (election_id, ward_id, code, centre_code, centre_name, stream, registered_voters)
               VALUES (%s, %s, '001001000100101', '001', 'School', 1, 500) RETURNING id""", (e, areas[-1])).fetchone()
        seat = c.execute("""INSERT INTO seats (election_id, office, area_id, station_form_type)
                            VALUES (%s, 'president', %s, '34A') RETURNING id""", (e, areas[0])).fetchone()
        assert station and seat
        c.execute("INSERT INTO candidates (seat_id, ballot_order, name) VALUES (%s, 1, 'Ann'), (%s, 2, 'Ben')", (seat["id"],) * 2)
        if opened:
            open_seats(c, e)
        f = c.execute("INSERT INTO forms (election_id, seat_id, form_type, station_id) VALUES (%s, %s, '34A', %s) RETURNING id",
                      (e, seat["id"], station["id"])).fetchone()
        assert f
    return version(f["id"], f"form {n}".encode())


def version(form_id: str, picture: bytes) -> str:
    storage.put("crops/test.png", CLOSE_UP, "image/png")
    storage.put("crops/row.png", ROW, "image/png")
    digest, key = storage.put_original(picture, "image/jpeg")
    with tx() as c:
        v = c.execute(
            """INSERT INTO form_versions (sha256, storage_key, media_type, bytes, source_url, fetched_at, prep)
               VALUES (%s, %s, 'image/jpeg', 1, 'u', now(), '{"crops": {"candidate_1": "crops/test.png"}, "asks": {"candidate_1": "crops/test.png"},
                       "boxes": {"candidate_1": "crops/row.png"}}') RETURNING id""",
            (digest, key)).fetchone()
        assert v
        settle.make_current(c, form_id, v["id"])
        set_status(c, v["id"], "needs_people")  # the AI has read it: until then volunteers get nothing of it
    return str(v["id"])


def ask(version_id: str, kind: str = "number", field: str = "candidate_1", reason: str = "doubt") -> str:
    with tx() as c:
        task = settle.open_task(c, version_id, kind, field, reason)
    assert task
    return task


def known_items(count: int) -> None:
    v = form()
    for _ in range(count):
        sql("""INSERT INTO tasks (version_id, kind, field, reason, priority, answers_needed, max_answers, known_answer)
               VALUES (%s, 'number', 'candidate_1', 'known', 1, 2, 9,
                 '{"candidate_1": {"as_written": "7", "value": 7, "mark": "written"}}')""", v)


class Phone:
    def __init__(self, ip: str | None = None, browser: str | None = None, trusted: bool = True) -> None:
        n = next(number)
        self.web = TestClient(app, base_url=SITE, client=(ip or f"10.{n >> 8 & 255}.{n & 255}.9", 1),
                              headers={"origin": SITE, "user-agent": browser or f"browser {n}"})
        assert self.web.post("/helpers", json={}).json() == {"started": True}
        sha = cookie_sha(self.web.cookies["helper"])
        self.id = one("SELECT id FROM helpers WHERE cookie_sha = %s", sha)
        if trusted:
            sql("UPDATE helpers SET trusted = true, known_right = 5 WHERE id = %s", self.id)

    def next(self) -> Any:
        reply = self.web.post("/tasks/next")
        assert reply.status_code in (200, 204), reply.text
        return reply.json() if reply.status_code == 200 else None

    def answer(self, claim: Row, text: str = "45", mark: str = "written") -> Any:
        return self.web.post(f"/claims/{claim['claim_id']}/answer", json={"mark": mark, "as_written": text})

    def do(self, text: str = "45", mark: str = "written") -> None:
        claim = self.next()
        assert claim
        reply = self.answer(claim, text, mark)
        assert (reply.status_code, reply.json()) == (200, {"received": True})

    def flag(self, claim: Row, problem: str) -> None:
        reply = self.web.post(f"/claims/{claim['claim_id']}/flag", json={"problem": problem})
        assert (reply.status_code, reply.json()) == (200, {"received": True})


def state(task: str) -> str:
    return str(one("SELECT state::text FROM tasks WHERE id = %s", task))


def result(version_id: str, field: str = "candidate_1") -> Row | None:
    rows = sql("SELECT * FROM field_results WHERE version_id = %s AND field = %s", version_id, field)
    return rows[0] if rows else None


def move(p: Phone, ip: str) -> None:
    """The phone goes to another network and keeps its cookie."""
    web = TestClient(app, base_url=SITE, client=(ip, 1), headers=dict(p.web.headers))
    web.cookies.set("helper", p.web.cookies["helper"])
    p.web = web


def report(v: str, task: str, problem: str, field: str, note: str = "") -> None:
    sql("INSERT INTO reports (version_id, problem, field, note, reporter_sha, task_id, network_sha) VALUES (%s, %s, %s, %s, 'x', %s, 'n')",
        v, problem, field, note, task)
    sql("UPDATE tasks SET ai_look = 'done' WHERE id = %s", task)


VALUES = {"candidate_1": 30, "candidate_2": 200, "total": 230, "registered": 500, "rejected": 4, "objected": 0, "disputed": 0, "valid": 230}


def settled_form(by: str = "ai") -> str:
    v = form()
    sql("""UPDATE form_versions SET prep = jsonb_build_object('gate', true, 'crops', %s::jsonb) WHERE id = %s""",
        json.dumps(dict.fromkeys(VALUES, "crops/test.png")), v)
    values = json.dumps({f: {"as_written": str(n), "value": n, "mark": "written"} for f, n in VALUES.items()})
    readings, task = None, None
    if by == "reviewer":
        task = one("""INSERT INTO tasks (version_id, kind, field, reason, priority, answers_needed, max_answers, state)
                      VALUES (%s, 'whole_form', 'whole_form', 'doubt', 1, 3, 9, 'reviewer') RETURNING id""", v)
        staff = one("INSERT INTO staff (handle, role) VALUES (%s, 'reviewer') RETURNING id", uuid.uuid4().hex)
        sql("""INSERT INTO review_cases (task_id, staff_id, decision, reason, decided_at)
               VALUES (%s, %s, %s, 'read on the photo', now())""", task, staff, values)
        sql("UPDATE tasks SET state = 'resolved', result = %s, closed_at = now() WHERE id = %s", values, task)
    else:
        sql("""UPDATE form_versions SET prep = '{"gate": true}' || prep WHERE id = %s""", v)
        readings = [one("""INSERT INTO readings (version_id, pass, model, generation, prompt_sha, images_sha, raw)
                           VALUES (%s, 'first_pass', %s, 1, 'p', 'i', '{"picture": "prepared"}') RETURNING id""", v, m) for m in ("a", "b")]
        sql("""INSERT INTO reading_values (reading_id, field, as_written, value, mark) SELECT r, e.key, e.value->>'as_written',
               (e.value->>'value')::int, 'written' FROM unnest(%s::bigint[]) r, jsonb_each(%s::jsonb) e""", readings, values)
    sql("""INSERT INTO field_results (version_id, field, as_written, value, mark, settled_by, reading_ids, task_id)
           SELECT %s, key, value->>'as_written', (value->>'value')::int, 'written', %s, %s, %s FROM jsonb_each(%s::jsonb)""",
        v, by, readings, task, values)
    sql("UPDATE form_versions SET votes_status = %s WHERE id = %s", "people_confirmed" if by == "reviewer" else "ai_agreed", v)
    return v


def printed_on_b(v: str, **changed: int) -> str:
    """A B form that lists this station with the same numbers."""
    b = one("""INSERT INTO forms (election_id, seat_id, form_type, area_id) SELECT f.election_id, f.seat_id, '34B', a.id
               FROM forms f JOIN areas a ON a.election_id = f.election_id AND a.kind = 'constituency' WHERE f.current_version_id = %s RETURNING id""", v)
    bv = version(b, f"b form {next(number)}".encode())
    cells = {f: {"as_written": str(n), "value": n, "mark": "written"} for f, n in (VALUES | changed).items() if f not in ("total", "objected", "disputed")}
    sql("INSERT INTO derived_rows (version_id, row_code, station_id, cells) SELECT %s, 'r', station_id, %s FROM forms WHERE current_version_id = %s",
        bv, json.dumps(cells), v)
    sql("INSERT INTO comparisons (version_id, row_code, a_version_id, result) VALUES (%s, 'r', %s, 'matches')", bv, v)
    return bv


def make(limit: int = 100) -> dict[str, set[str]]:
    with tx() as c:
        known.make_known_items(c, limit)
    found: dict[str, set[str]] = {}
    for r in sql("SELECT version_id, field FROM tasks WHERE reason = 'known' AND state = 'open'"):
        found.setdefault(r["version_id"], set()).add(r["field"])
    return found


def mark(task: str) -> None:
    """Someone marked this task's number as wrong."""
    t = sql("SELECT version_id, field FROM tasks WHERE id = %s", task)[0]
    reply = TestClient(app, base_url=SITE, headers={"origin": SITE}).post("/reports", json={**t, "problem": "wrong_number"})
    assert reply.status_code == 200
    assert one("SELECT count(*) FROM reports WHERE task_id = %s", task) == 1
