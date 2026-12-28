"""An election with forms in the real database, and the people and models who settle its numbers."""
import random
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from psycopg.types.json import Jsonb
from seat_kit import open_seats

from app import settle
from app.checks import Value
from app.db import Conn, Row, tx
from app.settling.asking import add_task
from app.settling.base import live_tasks

GOOD = {"candidate_1": 60, "candidate_2": 40, "total": 100, "registered": 200, "rejected": 3, "objected": 0,
        "disputed": 0, "valid": 100}  # fmt: skip
BLANK = Value("", None, "blank")


def n(value: int) -> Value:
    return Value(str(value), value, "written")


def votes(**changes: Value) -> dict[str, Value]:
    return {f: n(x) for f, x in GOOD.items()} | changes


def one(c: Conn, sql: str, *args: object) -> Row:
    row = c.execute(sql, args).fetchone()
    assert row is not None
    return row


def new_version(c: Conn) -> str:
    return str(one(c, """INSERT INTO form_versions (sha256, storage_key, media_type, bytes, source_url, fetched_at)
        VALUES (%s, 'k', 'image/jpeg', 1, 'u', now()) RETURNING id""", uuid.uuid4().hex * 2)["id"])  # fmt: skip


class Place:
    """An election with one ward, its stations, an MCA seat with two candidates, and an A form for each station."""

    def __init__(self, stations: int = 1) -> None:
        self.election = f"t-{uuid.uuid4().hex[:12]}"
        with tx() as c:
            c.execute("INSERT INTO elections (id, name, held_on) VALUES (%s, 't', '2027-08-10')", (self.election,))
            parent = None
            for kind, code in (("country", "0"), ("county", "004"), ("constituency", "019"), ("ward", "0094")):
                parent = one(c, """INSERT INTO areas (election_id, kind, code, name, parent_id)
                    VALUES (%s, %s, %s, 'x', %s) RETURNING id""", self.election, kind, code, parent)["id"]  # fmt: skip
            assert parent
            self.ward = parent
            self.seat = one(c, """INSERT INTO seats (election_id, office, area_id, station_form_type)
                VALUES (%s, 'mca', %s, '36A') RETURNING id""", self.election, parent)["id"]  # fmt: skip
            for i in (1, 2):
                c.execute("INSERT INTO candidates (seat_id, ballot_order, name) VALUES (%s, %s, 'n')", (self.seat, i))
            open_seats(c, self.election)
            self.codes = [f"0040190094{i:03}01" for i in range(1, stations + 1)]
            self.stations = [one(c, """INSERT INTO stations (election_id, ward_id, code, centre_code, centre_name, stream,
                registered_voters) VALUES (%s, %s, %s, %s, 'x', 1, 200) RETURNING id""",
                self.election, parent, code, code[10:13])["id"] for code in self.codes]  # fmt: skip
            self.forms = [self.form(c, "36A", station=s) for s in self.stations]
            self.versions = [self.publish(c, f) for f in self.forms]

    def form(self, c: Conn, form_type: str, station: int | None = None, area: int | None = None) -> str:
        return str(one(c, """INSERT INTO forms (election_id, seat_id, form_type, station_id, area_id)
            VALUES (%s, %s, %s, %s, %s) RETURNING id""", self.election, self.seat, form_type, station, area)["id"])  # fmt: skip

    def empty_seat(self, c: Conn) -> int:
        """Another seat over the same stations, with no candidates yet."""
        county = one(c, "SELECT id FROM areas WHERE election_id = %s AND kind = 'county'", self.election)["id"]
        return int(one(c, """INSERT INTO seats (election_id, office, area_id, station_form_type)
            VALUES (%s, 'governor', %s, '35A') RETURNING id""", self.election, county)["id"])  # fmt: skip

    def publish(self, c: Conn, form_id: str) -> str:
        version = new_version(c)
        settle.make_current(c, form_id, version)
        return version


@pytest.fixture
def place() -> Place:
    return Place()


@pytest.fixture
def v(place: Place) -> str:
    return place.versions[0]


@pytest.fixture
def agreed(v: str) -> str:
    with tx() as c:
        assert settle_ai(c, v, 1, votes())
    return v


def version(v: str) -> Row:
    with tx() as c:
        return one(c, "SELECT * FROM form_versions WHERE id = %s", v)


def result(v: str, field: str) -> Row | None:
    with tx() as c:
        return c.execute("SELECT * FROM field_results WHERE version_id = %s AND field = %s", (v, field)).fetchone()


def value(v: str, field: str) -> int | None:
    row = result(v, field)
    return row["value"] if row else None


def tasks(v: str, state: str = "open") -> dict[str, Row]:
    with tx() as c:
        rows = c.execute("SELECT * FROM tasks WHERE version_id = %s AND state = %s", (v, state)).fetchall()
    return {r["field"]: r for r in rows}


def tally(place: Place) -> int:
    """Votes for candidate 1, counted the way the public tally must."""
    with tx() as c:
        return int(one(c, """SELECT coalesce(sum(r.value), 0) AS n FROM forms f
            JOIN form_versions v ON v.id = f.current_version_id JOIN field_results r ON r.version_id = v.id
            WHERE f.seat_id = %s AND r.field = 'candidate_1' AND v.votes_status = ANY(%s)""",
            place.seat, list(settle.COUNTED))["n"])  # fmt: skip


def log(v: str) -> list[Row]:
    with tx() as c:
        return c.execute("SELECT * FROM audit_log WHERE detail->>'version_id' = %s ORDER BY seq", (v,)).fetchall()


def ask(v: str, field: str, reason: str = "report", kind: str = "number") -> str | None:
    with tx() as c:
        return settle.open_task(c, v, kind, field, reason)


def cells(answer: dict[str, Value]) -> dict[str, Row]:
    return {f: {"as_written": x.as_written, "value": x.value, "mark": x.mark} for f, x in answer.items()}


def read_by(c: Conn, v: str, generation: int, model: str, values: dict[str, Value], step: str = "first_pass",
            picture: str | None = "prepared") -> int:
    reading = int(one(c, """INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
        VALUES (%s, %s, %s, %s, %s, 'i', %s) RETURNING id""", v, generation, step, model, uuid.uuid4().hex,
        Jsonb({"picture": picture}))["id"])  # fmt: skip
    for f, x in values.items():
        c.execute("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, %s, %s, %s, %s)",
                  (reading, f, x.as_written, x.value, x.mark))  # fmt: skip
    return reading


def settle_ai(c: Conn, v: str, generation: int, values: dict[str, Value]) -> bool:
    """Two models read the form alike, after it was prepared."""
    settle_ready(c, v, generation, values)
    return settle.settle_ai(c, v, generation, values)


def settle_ready(c: Conn, v: str, generation: int = 1, values: dict[str, Value] | None = None) -> None:
    c.execute("""UPDATE form_versions SET prep = '{"gate": true}' || prep WHERE id = %s""", (v,))
    settle.advance(c, v, generation, "preprocessed")
    for model in ("a", "b"):
        read_by(c, v, generation, model, values or votes())


def answers(c: Conn, task: str, answer: dict[str, Value], count: int, networks: int = 99, counts: bool = True) -> None:
    """Different trusted helpers give this answer to a task."""
    for i in range(count):
        helper = one(c, "INSERT INTO helpers (cookie_sha, trusted) VALUES (%s, true) RETURNING id", uuid.uuid4().hex)["id"]
        c.execute("""INSERT INTO claims (task_id, helper_id, network_sha, state, expires_at, answer, counts, answered_at)
            VALUES (%s, %s, %s, 'answered', now(), %s, %s, now())""",
            (task, helper, f"{task}{answer}{i % networks}", Jsonb(cells(answer)), counts))  # fmt: skip


def settle_task(c: Conn, v: str, answer: dict[str, Value], by: Any = "people", field: str | None = None) -> bool:
    """Enough people (or reviewers) give this answer to the live task."""
    field = field or next(iter(answer))
    task = one(c, f"SELECT * FROM tasks WHERE version_id = %s AND field = %s AND {settle.LIVE}", v, field)
    if by == "people":
        if not settle.ai_saw(c, task["id"], cells(answer)):  # people may only confirm what some AI reading saw
            generation = one(c, "SELECT generation FROM form_versions WHERE id = %s", v)["generation"]
            read_by(c, v, generation, "c", answer, picture="marked")
        answers(c, task["id"], answer, task["answers_needed"])
        return settle.settle_task(c, task["id"], cells(answer), "people", "enough people gave the same answer")
    c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s", (task["id"],))
    for _ in range(2):
        staff = one(c, "INSERT INTO staff (handle, role) VALUES (%s, 'reviewer') RETURNING id", uuid.uuid4().hex)["id"]
        c.execute("INSERT INTO review_cases (task_id, staff_id, decision, reason, decided_at) VALUES (%s, %s, %s, 'r', now())",
                  (task["id"], staff, Jsonb(cells(answer))))  # fmt: skip
    return settle.settle_task(c, task["id"], cells(answer), "reviewer", "looked at the photo")


def people(v: str, field: str, x: Value) -> None:
    with tx() as c:
        assert settle_task(c, v, {field: x})


def reviewer(v: str, field: str, x: Value) -> None:
    """A reviewer decides, on the live task or on one opened for this."""
    with tx() as c:
        if field not in live_tasks(c, v):
            add_task(c, v, "station" if field == "station" else "number", field, "doubt", for_reviewer=True)
        assert settle_task(c, v, {field: x}, "reviewer")


def whole_form(v: str, answer: dict[str, Value], by: Any = "people") -> None:
    with tx() as c:
        assert settle_task(c, v, answer, by, "whole_form")


def race(*work: Callable[[Conn], Any]) -> None:
    """Run each piece of work in its own transaction at the same moment."""
    gate = threading.Barrier(len(work))

    def run(job: Callable[[Conn], Any]) -> None:
        with tx() as c:
            c.execute("SELECT 1")
            gate.wait(10)
            job(c)
            time.sleep(random.uniform(0, 0.02))

    with ThreadPoolExecutor(len(work)) as threads:
        for done in [threads.submit(run, w) for w in work]:
            done.result(20)


def corrections(v: str) -> list[tuple[int, int, str]]:
    with tx() as c:
        rows = c.execute("SELECT * FROM corrections WHERE version_id = %s ORDER BY id", (v,)).fetchall()
    assert all(r["task_id"] for r in rows)
    return [(r["old"]["value"], r["new"]["value"], r["decided_by"]) for r in rows]


def report(v: str, field: str, count: int = 1) -> str | None:
    """As the public page does it: save the report, open the task, link them."""
    with tx() as c:
        ids = [one(c, """INSERT INTO reports (version_id, problem, field, reporter_sha, network_sha)
            VALUES (%s, 'wrong_number', %s, %s, %s) RETURNING id""", v, field, uuid.uuid4().hex, uuid.uuid4().hex)["id"] for _ in range(count)]  # fmt: skip
        task = settle.open_task(c, v, "number", field, "report")
        c.execute("UPDATE reports SET task_id = %s WHERE id = ANY(%s)", (task, ids))
    return task


@pytest.fixture(params=range(5))
def again(request: pytest.FixtureRequest) -> Iterator[int]:
    yield request.param
