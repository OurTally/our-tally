"""An election with forms that queue 1 has finished with, and a stand-in for OpenRouter."""
import base64
import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from psycopg.types.json import Jsonb
from seat_kit import open_seats

from app import settle, storage
from app.config import settings
from app.db import Conn, Row, tx
from app.workers import first_pass, images, openrouter, prompts, reading, second_pass, steps

ONE, TWO = (m.name for m in reading.FIRST)
STRONG = reading.SECOND[0].name
FIELDS = ["candidate_1", "candidate_2", "total", "registered", "rejected", "objected", "disputed", "valid"]
GOOD = dict(zip(FIELDS, ["060", "———40", "100", "200", "3", "000", "0", "100"], strict=True))
BENCH = Path(__file__).resolve().parents[2] / "bench"
SCANS = sorted(Path(os.environ.get("TEST_SCANS", "/nonexistent")).glob("*.pdf"))
WARD = ["ATHMAN ZENA LUWA", "BAHOLA FREDRICK JOHN", "DAE MOHAMED MGAWA", "HAMISI MOHAMED BERHE", "HIYESA ODHA ILU", "JARA MOHAMED ALI", "JARHA DHIDHA MOHAMED", "JOEL CHEKEA KOMORA", "KOFA EZEKIEL MCHAWALA", "MARO BARAKATUH GUYO", "MARO SOPHIA HAMADAWA", "MOHAMED SALIMU ABIRICHO", "OBARA JARED", "ONCHAGA RASHID MARIERA", "SALIM OMAR GUYO", "WAYU PASCAL GALOGALO"]


def one(c: Conn, sql: str, *args: object) -> Row:
    row = c.execute(sql, args).fetchone()
    assert row is not None
    return row


class Models:
    """Stands in for OpenRouter. Give each model its answers in order; the last one repeats."""

    def __init__(self) -> None:
        self.answers: dict[str, list[Any]] = {}
        self.asked: list[Row] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.asked.append(body)
        queue = self.answers.get(body["model"]) or self.answers[STRONG]  # both strong models answer alike, unless told otherwise
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        host = body["provider"]["only"][0].split("/")[0]
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return httpx.Response(200, json={"provider": host, "model": body["model"], "choices": [{"message": {"content": text}}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001}})


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> Iterator[Models]:
    stub = Models()
    monkeypatch.setattr(openrouter, "client", httpx.Client(base_url="https://x.test", transport=httpx.MockTransport(stub)))
    monkeypatch.setattr(settings, "openrouter_api_key", "secret-key")
    yield stub


def new_version(c: Conn, data: bytes | None = None, media_type: str = "image/jpeg") -> str:
    digest, key = storage.put_original(data or uuid.uuid4().bytes, media_type)
    return str(one(c, """INSERT INTO form_versions (sha256, storage_key, media_type, bytes, source_url, fetched_at)
        VALUES (%s, %s, %s, 1, 'u', now()) RETURNING id""", digest, key, media_type)["id"])


class Place:
    """An open election with one ward, one station and an MCA seat."""

    def __init__(self, names: list[str], code: str = "004019009403001", register: int = 200, centre: str = "Forest") -> None:
        self.election = f"t-{uuid.uuid4().hex[:12]}"
        with tx() as c:
            c.execute("UPDATE elections SET status = 'closed'")
            c.execute("INSERT INTO elections (id, name, held_on, status) VALUES (%s, 't', '2027-08-10', 'open')", (self.election,))
            parent = None
            for kind, area in (("country", "0"), ("county", code[:3]), ("constituency", code[3:6]), ("ward", code[6:10])):
                parent = one(c, """INSERT INTO areas (election_id, kind, code, name, parent_id) VALUES (%s, %s, %s, 'x', %s)
                    RETURNING id""", self.election, kind, area, parent)["id"]
            self.ward = parent
            self.seat = one(c, """INSERT INTO seats (election_id, office, area_id, station_form_type) VALUES (%s, 'mca', %s, '36A')
                RETURNING id""", self.election, parent)["id"]
            for i, name in enumerate(names, 1):
                c.execute("INSERT INTO candidates (seat_id, ballot_order, name) VALUES (%s, %s, %s)", (self.seat, i, name))
            open_seats(c, self.election)
            self.code = code
            self.station = one(c, """INSERT INTO stations (election_id, ward_id, code, centre_code, centre_name, stream,
                registered_voters) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""", self.election, parent, code, code[10:13],
                centre, int(code[13:]), register)["id"]

    def version(self, form_type: str = "36A", data: bytes | None = None, media_type: str = "image/jpeg") -> str:
        station, area = (self.station, None) if form_type == "36A" else (None, self.ward)
        with tx() as c:
            form = one(c, """INSERT INTO forms (election_id, seat_id, form_type, station_id, area_id) VALUES (%s, %s, %s, %s, %s)
                RETURNING id""", self.election, self.seat, form_type, station, area)["id"]
            version = new_version(c, data, media_type)
            settle.make_current(c, form, version)
        return version

    def ready(self, form_type: str = "36A", **prep: Any) -> str:
        """A form that queue 1 has finished with."""
        version = self.version(form_type)
        for name in ("page", "table", "row"):
            storage.put(f"derived/test/{name}.jpg", name.encode(), "image/jpeg")
        storage.put("derived/test/box.jpg", images.jpeg(np.full((140, 500, 3), 235, np.uint8)), "image/jpeg")
        crops = dict.fromkeys(FIELDS, "derived/test/row.jpg") if form_type == "36A" else {}
        full = {"page": "derived/test/page.jpg", "original": "derived/test/page.jpg", "table": "derived/test/table.jpg",
                "crops": crops, "boxes": dict.fromkeys(crops, "derived/test/box.jpg"), "looks": images.LOOKS, "gate": True, "why": "",
                "empty_boxes": [], "other_station": False} | prep
        with tx() as c:
            assert settle.advance(c, version, 1, "preprocessed")
            c.execute("UPDATE form_versions SET prep = %s WHERE id = %s", (Jsonb(full), version))
        return version


@pytest.fixture
def place() -> Place:
    with tx() as c:  # speeds that an earlier test left behind
        c.execute("DELETE FROM pace_use")
        c.execute("DELETE FROM paces")
    return Place(["Ann One", "Bob Two"])


def state(version: str) -> tuple[str, dict[str, int | None], set[str]]:
    """Status, settled numbers, and the fields people are asked about."""
    with tx() as c:
        status = one(c, "SELECT votes_status AS s FROM form_versions WHERE id = %s", version)["s"]
        settled = {r["field"]: r["value"] for r in c.execute("SELECT * FROM field_results WHERE version_id = %s", (version,))}
        asked = {r["field"] for r in c.execute("SELECT field FROM tasks WHERE version_id = %s AND state = 'open'", (version,))}
    return status, settled, asked


def costs(version: str) -> list[tuple[str, bool]]:
    with tx() as c:
        return [(r["model"], r["ok"]) for r in c.execute("SELECT * FROM costs WHERE version_id = %s ORDER BY model, id", (version,))]


def jobs(version: str, name: str) -> list[Row]:
    with tx() as c:
        return c.execute("""SELECT status::text, scheduled_at > now() AS waits FROM procrastinate_jobs
                            WHERE queue_name = %s AND args->>'version_id' = %s""", (name, version)).fetchall()


def both_steps(version: str) -> None:
    """The first pass and, if it is needed, its second job."""
    first_pass.step(version, 1)
    first_pass.step(version, 1)


def shown(request: Row) -> list[str]:
    """Which stored pictures a model was sent."""
    urls = [p["image_url"]["url"] for p in request["messages"][0]["content"] if p["type"] == "image_url"]
    seen = [base64.b64decode(u.split(",")[1]) for u in urls]
    return [b.decode() if len(b) < 10 else "box" for b in seen]


NUMBERS = {f: prompts.value(v).value for f, v in GOOD.items()}


class Context:
    """The last try of a job."""

    class job:
        attempts = 4


def last_try(version: str) -> None:
    steps.run_step("first_pass", Context, version, 1, first_pass.step)  # type: ignore[arg-type]


@pytest.fixture
def clean_settings() -> Iterator[None]:
    """No earlier spending today, and every setting put back afterwards."""
    with tx() as c:
        c.execute("DELETE FROM costs")
        c.execute("DELETE FROM settings WHERE key = 'ai_spent_today'")  # their running total
        before = c.execute("SELECT key, value FROM settings").fetchall()
    yield
    with tx() as c:
        c.execute("DELETE FROM costs")
        c.execute("DELETE FROM settings")
        for r in before:
            c.execute("INSERT INTO settings (key, value) VALUES (%s, %s)", (r["key"], Jsonb(r["value"])))


def set_(key: str, value: Any) -> None:
    with tx() as c:
        c.execute("INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                  (key, Jsonb(value)))


def escalate(place: Place, models: Models, one_: Any, two: Any, three: Any, **prep: Any) -> str:
    version = place.ready(**prep)
    models.answers = {ONE: [one_], TWO: [two], STRONG: [three]}
    both_steps(version)
    assert state(version)[0] == "escalated"
    second_pass.step(version, 1)
    return version
