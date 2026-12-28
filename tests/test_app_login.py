"""The app and the workers can do their whole job as the restricted login."""
import asyncio
import hashlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from crowd_kit import clean
from fastapi.testclient import TestClient
from procrastinate import PsycopgConnector
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from role_kit import ROLE, login
from seat_kit import open_seats

from app import auth, db, health, invitations, limits, open_file, practice, settle, snapshots
from app.checks import Value
from app.config import settings
from app.db import Conn, Row, tx
from app.jobs import QUEUES, queue
from app.main import app
from app.service_accounts import create
from ops.verify import audit_problems

__all__ = ["clean", "login"]

STATION = "004019009403001"
SITE = "https://testserver"


@pytest.fixture
def restricted(login: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """From here the app itself logs in as the role."""
    with ConnectionPool[Conn](login, min_size=0, max_size=5, kwargs={"row_factory": dict_row}) as pool:
        monkeypatch.setattr(db, "pool", pool)
        with tx() as c:
            who = c.execute("SELECT current_user AS name").fetchone()
        assert who == {"name": ROLE}
        yield


def rows(query: str, *args: Any) -> list[Row]:
    with tx() as c:
        return c.execute(query, args).fetchall()


def loaded(web: TestClient, headers: Row, election: str) -> None:
    lists: list[tuple[str, Any]] = [
        ("", {"name": "Test", "held_on": "2027-08-10"}), ("", {"name": "Test again", "held_on": "2027-08-10"}),
        ("/counties", [{"code": "004", "name": "Tana"}]),
        ("/constituencies", [{"code": "019", "name": "Bura", "county_code": "004"}]),
        ("/wards", [{"code": "0094", "name": "Chewele", "constituency_code": "019"}]),
        ("/polling-stations", [{"code": STATION, "ward_code": "0094", "centre_code": "030", "centre_name": "School", "stream": 1,
                                "registered_voters": 500}]),
        ("/seats", [{"office": "president", "area_kind": "country", "area_code": "000", "form_type": "34A"}]),
        ("/candidates", [{"office": "president", "area_code": "000", "ballot_order": n, "name": f"P{n}"} for n in (1, 2)])]
    for path, body in lists:
        r = web.put(f"/elections/{election}{path}", json=body, headers=headers)
        assert r.status_code == 200, r.text


def upload(web: TestClient, headers: Row, election: str) -> str:
    data = b"\xff\xd8\xff" + uuid.uuid4().bytes
    r = web.post("/forms", headers=headers, files={"file": ("x", data)}, data={
        "sha256": hashlib.sha256(data).hexdigest(), "election_id": election, "fetched_at": datetime.now(UTC).isoformat(),
        "source_url": "https://forms.iebc.or.ke/result_forms/live/12/1/F34A-004-019-0094-030-01.PDF"})
    assert r.status_code == 202, r.text
    return str(web.get(f"/uploads/{r.json()['upload_id']}", headers=headers).json()["version_id"])


def read_by_ai(version: str) -> None:
    fields = {"candidate_1": 45, "candidate_2": 55, "total": 100, "registered": 500, "rejected": 0, "objected": 0, "disputed": 0, "valid": 100}
    with tx() as c:
        for step, model in (("first_pass", "a"), ("second_pass", "b")):
            r = c.execute("""INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
                             VALUES (%s, 1, %s, %s, 'p', 'i', '{"picture": "both"}') RETURNING id""", (version, step, model)).fetchone()
            assert r
            for f, n in fields.items():
                c.execute("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, %s, %s, %s, 'written')",
                          (r["id"], f, str(n), n))
        assert settle.advance(c, version, 1, "preprocessed")
        assert settle.settle_ai(c, version, 1, {f: Value(str(n), n, "written") for f, n in fields.items()})


def test_the_app_does_its_whole_job_as_this_login(login: str, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    client_id, secret = create("roles")  # made by the owner, before the app starts
    request.getfixturevalue("restricted")
    monkeypatch.setattr(settings, "site_url", SITE)
    monkeypatch.setattr(open_file, "opens", lambda data, kind: True)
    monkeypatch.setattr(practice, "CHANCE", 0.0)
    for action, (_, _, seconds) in list(limits.LIMITS.items()):
        monkeypatch.setitem(limits.LIMITS, action, (100_000, 100_000, seconds))
    election = f"t-{uuid.uuid4().hex[:12]}"
    with TestClient(app, base_url=SITE) as web:
        token = web.post("/oauth/token", data={"grant_type": "client_credentials"}, auth=(client_id, secret)).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        loaded(web, headers, election)
        version = upload(web, headers, election)
        with tx() as c:
            c.execute("UPDATE elections SET status = 'open' WHERE id = %s", (election,))
            open_seats(c, election)
        read_by_ai(version)
        assert rows("SELECT votes_status::text AS s FROM form_versions WHERE id = %s", version) == [{"s": "ai_agreed"}]
        r = web.post("/reports", json={"version_id": version, "problem": "wrong_number", "field": "candidate_1"}, headers={"origin": SITE})
        assert r.status_code < 300, r.text
    with tx() as c:
        c.execute("UPDATE tasks SET ai_look = 'gave_up' WHERE version_id = %s", (version,))

    for n in range(5):  # a disputed number needs five people
        with TestClient(app, base_url=SITE, client=(f"10.0.{n}.9", 1), headers={"origin": SITE, "user-agent": f"b{n}"}) as phone:
            assert phone.post("/helpers", json={}).json() == {"started": True}
            with tx() as c:
                c.execute("UPDATE helpers SET trusted = true, known_right = 5 WHERE cookie_sha = %s", (auth.cookie_sha(phone.cookies["helper"]),))
            claim = phone.post("/tasks/next").json()
            r = phone.post(f"/claims/{claim['claim_id']}/answer", json={"mark": "written", "as_written": "45"})
            assert r.json() == {"received": True}, r.text
    assert rows("SELECT value, settled_by::text, under_review FROM field_results WHERE version_id = %s AND field = 'candidate_1'", version) == [
        {"value": 45, "settled_by": "people", "under_review": False}]

    with tx() as c:
        c.execute("UPDATE settings SET value = 'true' WHERE key = 'invitations_on'")
        c.execute("UPDATE helpers SET push = '{\"endpoint\": \"https://x.test/1\"}', quiet = '{\"nights\": true}' WHERE NOT suspended")
        assert settle.open_task(c, version, "number", "candidate_2", "report")
        c.execute("UPDATE claims SET answered_at = now() - interval '1 day'")
    with tx() as c:
        invitations.choose(c, datetime.now(UTC))
    with tx() as c:
        assert health.status()["database"]  # false when any of its questions is refused
    assert snapshots.publish(election)

    with tx() as c:
        settle.reprocess(c, version, "read it again")
        settle.reject_version(c, version, "wrong form", "reviewer")
    with tx() as c:
        assert audit_problems(c)[0] == []


def test_the_workers_run_as_this_login(login: str, restricted: None) -> None:
    """A job is taken, fails for good on a file that is no picture, and is marked so."""
    with tx() as c:
        c.execute("""INSERT INTO procrastinate_jobs (queue_name, task_name, args)
                     VALUES ('preprocess', 'preprocess', '{"version_id": "ver_none", "generation": 1}')""")

    async def work() -> None:
        with queue.replace_connector(PsycopgConnector(conninfo=login)) as q:
            async with q.open_async():
                await q.run_worker_async(queues=list(QUEUES), wait=False, delete_jobs="never", install_signal_handlers=False)

    asyncio.run(work())
    done = rows("SELECT status::text FROM procrastinate_jobs WHERE args->>'version_id' = 'ver_none'")
    assert done == [{"status": "succeeded"}]
