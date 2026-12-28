"""One election with a few stations, and short ways to use it. For the tests of setup, uploads and public pages."""
import hashlib
import secrets
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from seat_kit import open_seats

from app import limits, settle
from app.config import settings
from app.db import Row, tx
from app.main import app
from app.routes import public
from app.service_accounts import create
from app.settle import Value

HOST = "https://forms.iebc.or.ke/result_forms/live/12/1"
START = datetime(2026, 1, 1, tzinfo=UTC)
A1, A2, A3 = "004019009403001", "004019009403002", "004019009403101"


@pytest.fixture(autouse=True)
def roomy_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    for action, (_, _, seconds) in list(limits.LIMITS.items()):
        monkeypatch.setitem(limits.LIMITS, action, (100_000, 100_000, seconds))


@pytest.fixture(autouse=True)
def our_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "site_url", "http://testserver")


@pytest.fixture(autouse=True)
def fresh_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(public, "KEEP", 0)


@pytest.fixture
def web() -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c


@pytest.fixture(scope="module")
def account() -> tuple[str, str]:
    return create("test scraper")


@pytest.fixture
def auth(web: TestClient, account: tuple[str, str]) -> dict[str, str]:
    r = web.post("/oauth/token", data={"grant_type": "client_credentials"}, auth=account)
    assert r.status_code == 200 and r.json()["expires_in"] == 900
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def sql(query: str, *args: Any) -> list[Row]:
    with tx() as c:
        cur = c.execute(query, args)
        return cur.fetchall() if cur.description else []


def station(code: str, voters: int = 500, name: str = "Example Primary School") -> Row:
    return {"code": code, "ward_code": code[6:10], "centre_code": code[10:13], "centre_name": name,
            "stream": int(code[13:]), "registered_voters": voters}


PRESIDENT = {"office": "president", "area_kind": "country", "area_code": "000", "form_type": "34A"}
CANDIDATES = [{"office": "president", "area_code": "000", "ballot_order": n, "name": f"Person {n}", "party": f"P{n}"}
              for n in (1, 2)]


class Site:
    """One election and short ways to use it."""

    def __init__(self, web: TestClient, auth: dict[str, str]) -> None:
        self.web, self.auth, self.id = web, auth, f"t-{uuid.uuid4().hex[:12]}"

    def put(self, kind: str, rows: Any) -> Any:
        path = f"/elections/{self.id}" + (f"/{kind}" if kind else "")
        return self.web.put(path, json=rows, headers=self.auth)

    def places(self) -> "Site":
        for kind, rows in (("", {"name": "Test", "held_on": "2027-08-10"}),
                           ("counties", [{"code": "004", "name": "Tana"}]),
                           ("constituencies", [{"code": "019", "name": "Bura", "county_code": "004"}]),
                           ("wards", [{"code": "0094", "name": "Chewele", "constituency_code": "019"}])):
            assert self.put(kind, rows).status_code == 200
        return self

    def ready(self) -> "Site":
        self.places()
        for kind, rows in (("polling-stations", [station(A1), station(A2), station(A3)]), ("seats", [PRESIDENT]),
                           ("candidates", CANDIDATES)):
            r = self.put(kind, rows)
            assert r.status_code == 200, r.text
        return self

    def change(self, kind: str, rows: Any) -> Any:
        """Change the setup of an open election, without the admin that this waits for."""
        self.status("draft")
        r = self.put(kind, rows)
        self.status("open")
        return r

    def status(self, status: str) -> None:
        with tx() as c:
            c.execute("UPDATE elections SET status = %s::election_status WHERE id = %s", (status, self.id))
            if status == "open":
                open_seats(c, self.id)

    def upload(self, code: str = A1, data: bytes | None = None, minutes: int = 0, form: str = "34A", **more: Any) -> Any:
        data = data if data is not None else photo()
        name = f"F{form}-{code[:3]}-{code[3:6]}-{code[6:10]}-{code[10:13]}-{code[13:]}.PDF"
        fields = {"sha256": hashlib.sha256(data).hexdigest(), "source_url": f"{HOST}/{name}", "election_id": self.id,
                  "fetched_at": (START + timedelta(minutes=minutes)).isoformat(), **more}
        return self.web.post("/forms", headers=self.auth, files={"file": ("x", data)},
                             data={k: v for k, v in fields.items() if v is not None})

    def version(self, reply: Any) -> str:
        assert reply.status_code in (200, 202), reply.text
        up = self.web.get(f"/uploads/{reply.json()['upload_id']}", headers=self.auth)
        return str(up.json()["version_id"])

    def seat(self) -> int:
        return int(self.web.get(f"/elections/{self.id}/seats").json()["items"][0]["id"])

    def results(self) -> Any:
        r = self.web.get("/results", params={"election": self.id, "seat": self.seat()})
        assert r.status_code == 200, r.text
        return r.json()

    def form(self, version: str) -> Any:
        r = self.web.get(f"/forms/{form_of(version)}")
        assert r.status_code == 200, r.text
        return r.json()

    def settled(self, code: str = A1, votes: tuple[int, int] = (45, 55)) -> str:
        v = self.version(self.upload(code))
        self.status("open")  # votes are read, and reported, only after that
        ai(v, votes)
        return v


@pytest.fixture
def site(web: TestClient, auth: dict[str, str]) -> Site:
    """Still a draft: changes to its setup apply at once, and the public cannot see it."""
    return Site(web, auth).ready()


@pytest.fixture
def open_site(web: TestClient, auth: dict[str, str]) -> Site:
    """Import it as `site` where the public pages are tested."""
    opened = Site(web, auth).ready()
    opened.status("open")
    return opened


def photo() -> bytes:
    """A small real JPEG, different every time."""
    picture = np.frombuffer(secrets.token_bytes(48 * 48), np.uint8).reshape(48, 48)
    return bytes(cv2.imencode(".jpg", picture)[1].tobytes())


def form_of(version: str) -> str:
    return str(sql("SELECT form_id FROM form_versions WHERE id = %s", version)[0]["form_id"])


def current(version: str) -> bool:
    with tx() as c:
        return settle.is_current(c, version)


def val(n: int) -> Value:
    return Value(f"{n:03}", n, "written")


def ai(version: str, votes: tuple[int, int] = (45, 55)) -> None:
    total = sum(votes)
    voters = sql("""SELECT s.registered_voters AS n FROM stations s JOIN forms f ON f.station_id = s.id
                    JOIN form_versions v ON v.form_id = f.id WHERE v.id = %s""", version)[0]["n"]
    values = {"candidate_1": val(votes[0]), "candidate_2": val(votes[1]), "total": val(total), "valid": val(total),
              "registered": val(voters), "rejected": val(3), "objected": val(0), "disputed": val(0)}
    with tx() as c:
        c.execute("""UPDATE form_versions SET prep = prep || '{"gate": true}' WHERE id = %s""", (version,))
        settle.advance(c, version, 1, "preprocessed")
        for model in ("a", "b"):
            r = c.execute("""INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
                             VALUES (%s, 1, 'first_pass', %s, 'p', 'i', '{"picture": "prepared"}') RETURNING id""", (version, model)).fetchone()
            assert r
            for f, x in values.items():
                c.execute("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, %s, %s, %s, %s)",
                          (r["id"], f, x.as_written, x.value, x.mark))
        assert settle.settle_ai(c, version, 1, values)


def people(version: str, field: str, value: Value, by: Any = "people", reason: str = "checked") -> None:
    decide(version, field, {field: value}, by, reason)


def decide(version: str, field: str, values: dict[str, Value], by: Any = "people", reason: str = "checked") -> None:
    """Enough people, or two reviewers, give this answer to the live task on `field`."""
    task = sql(f"SELECT * FROM tasks WHERE version_id = %s AND field = %s AND {settle.LIVE}", version, field)[0]
    answer = {f: {"as_written": x.as_written, "value": x.value, "mark": x.mark} for f, x in values.items()}
    for n in range(task["answers_needed"] if by == "people" else 2):
        who = uuid.uuid4().hex
        if by == "people":
            helper = sql("INSERT INTO helpers (cookie_sha, trusted) VALUES (%s, true) RETURNING id", who)[0]["id"]
            sql("""INSERT INTO claims (task_id, helper_id, network_sha, state, expires_at, answer, counts, answered_at)
                   VALUES (%s, %s, %s, 'answered', now(), %s, true, now())""", task["id"], helper, f"n{n}", Jsonb(answer))
        else:
            staff = sql("INSERT INTO staff (handle, role) VALUES (%s, 'reviewer') RETURNING id", who)[0]["id"]
            sql("INSERT INTO review_cases (task_id, staff_id, decision, reason, decided_at) VALUES (%s, %s, %s, %s, now())",
                task["id"], staff, Jsonb(answer), reason)
    sql("UPDATE tasks SET state = %s::task_state WHERE id = %s", "open" if by == "people" else "reviewer", task["id"])
    with tx() as c:
        assert settle.settle_task(c, task["id"], answer, by, reason)


def mark(web: TestClient, version: str, who: str = "", problem: str = "wrong_number", field: str | None = "candidate_1",
         note: str = "") -> Any:
    cookie = {"Cookie": f"reporter={who or uuid.uuid4().hex}", "Sec-Fetch-Site": "same-origin"}
    home = f"10.{secrets.randbelow(255)}.{secrets.randbelow(255)}.1" if not who else "10.0.0.1"  # each person has a network
    return TestClient(web.app, client=(home, 1)).post("/reports", headers=cookie,
                    json={"version_id": version, "problem": problem, "field": field, "note": note})


ALL = ("candidate_1", "candidate_2", "total", "valid", "registered", "rejected", "objected", "disputed")


def figures(*n: int) -> dict[str, Value]:
    return {f: val(x) for f, x in zip(ALL, n, strict=True)}
