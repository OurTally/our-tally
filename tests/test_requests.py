"""Rules for every request: a change sent twice, maintenance, limits, headers and a lost database."""
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg_pool
import pytest
from crowd_kit import SITE, Phone, ask, clean, form, one, sql
from fastapi.testclient import TestClient
from psycopg.errors import DeadlockDetected
from staff_kit import Person
from starlette.requests import Request

from app import db, limits, main, service_accounts
from app.main import app

__all__ = ["clean"]


def browser(ip: str = "10.70.0.1") -> TestClient:
    return TestClient(app, base_url=SITE, client=(ip, 1), headers={"origin": SITE}, raise_server_exceptions=False)


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid.uuid4().hex}


# Sent twice ---------------------------------------------------------------------------------------------------

def test_a_mark_sent_again_after_a_lost_reply_counts_once() -> None:
    v, same = form(), key()
    body = {"version_id": v, "problem": "wrong_form"}
    replies = [browser().post("/reports", json=body, headers=same) for _ in range(2)]
    assert [(r.status_code, r.json()) for r in replies] == [(200, {"received": True})] * 2
    assert "set-cookie" in replies[0].headers and "set-cookie" not in replies[1].headers
    assert one("SELECT count(*) FROM reports WHERE version_id = %s", v) == 1
    assert browser().post("/reports", json={**body, "problem": "bad_photo"}, headers=same).json()["code"] == "key_reused"
    assert browser("10.70.0.2").post("/reports", json=body, headers=same).status_code == 200  # another person's key
    assert one("SELECT count(*) FROM reports WHERE version_id = %s", v) == 2


def test_the_same_change_at_the_same_moment_runs_once() -> None:
    v, same = form(), key()
    body = {"version_id": v, "problem": "wrong_form"}
    with ThreadPoolExecutor(4) as many:
        codes = list(many.map(lambda w: w.post("/reports", json=body, headers=same).status_code, [browser() for _ in range(4)]))
    assert codes == [200] * 4 and one("SELECT count(*) FROM reports WHERE version_id = %s", v) == 1


def test_a_new_secret_is_never_stored_and_never_made_twice() -> None:
    account, admin, same = service_accounts.create(uuid.uuid4().hex)[0], Person("admin"), key()
    ask_for = {"new_secret": True, "reason": "replace it"}
    first, second = (admin.web.patch(f"/admin/service-accounts/{account}", json=ask_for, headers=same) for _ in range(2))
    secret = first.json()["client_secret"]
    assert (second.status_code, second.json()["code"]) == (409, "already_done") and secret not in second.text
    assert not sql("SELECT 1 FROM idempotency WHERE position(%s in convert_from(reply, 'UTF8')) > 0", secret)


def test_a_refused_change_may_be_sent_again_and_stored_rows_name_nobody() -> None:
    ask(form())
    p, same = Phone(), key()
    path = f"/claims/{p.next()['claim_id']}/answer"
    assert p.web.post(path, json={"mark": "written", "as_written": "x"}, headers=same).status_code == 422
    assert p.web.post(path, json={"mark": "blank"}, headers=same).json() == {"received": True}
    rows = sql("SELECT * FROM idempotency WHERE route LIKE %s", f"POST {path}%")
    who = sql("SELECT cookie_sha, network_sha, id FROM helpers WHERE id = %s", p.id)[0]
    assert len(rows) == 1 and not any(str(x) in str(rows) for x in who.values())


# The site as a whole ------------------------------------------------------------------------------------------

def test_maintenance_stops_changes_but_not_reading_and_an_admin_can_still_get_in() -> None:
    admin, p = Person("admin"), Phone()
    sql("UPDATE settings SET value = 'true' WHERE key = 'maintenance_on'")
    try:
        for reply in (p.web.post("/tasks/next"), p.web.post("/reports", json={}), p.web.post("/oauth/token")):
            assert (reply.status_code, reply.json()["code"], reply.headers["retry-after"]) == (503, "maintenance", "300")
        assert p.web.get("/elections").status_code == p.web.get("/leaders").status_code == 200
        assert admin.sign_in().status_code == 201
        assert admin.web.patch("/admin/settings", json={"reason": "still works"}).status_code == 200
    finally:
        sql("UPDATE settings SET value = 'false' WHERE key = 'maintenance_on'")
    assert p.web.post("/tasks/next").status_code == 204


@pytest.mark.parametrize("action", ["task", "sign_in"])
def test_a_limit_holds_across_the_edge_of_a_window(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    allowed, _, seconds = limits.LIMITS[action]
    request = Request({"type": "http", "client": ("10.71.0.1", 1), "headers": []})
    start, sent = (2_000_000_000 // seconds + 1) * seconds, []
    for now in range(start - seconds, start + 2 * seconds, seconds // 20):
        monkeypatch.setattr(limits.time, "time", lambda now=now: now)
        for _ in range(allowed // 4 + 1):
            try:
                limits.limit(action, request, action)
                sent.append(now)
            except limits.HTTPException as e:
                assert e.headers and 0 < int(e.headers["Retry-After"]) <= seconds * 1.1
    assert len(sent) >= 2 * allowed
    assert max(sum(t - seconds < s <= t for s in sent) for t in sent) == allowed


def test_a_lost_database_is_503_and_other_trouble_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    dead: Any = psycopg_pool.ConnectionPool("host=127.0.0.1 port=1 connect_timeout=1", min_size=0, max_size=2, open=False, timeout=0.5)
    with monkeypatch.context() as m:
        m.setattr(db, "pool", dead)
        for reply in (browser().get("/elections"), browser().post("/tasks/next")):
            assert (reply.status_code, reply.json()["code"], reply.headers["retry-after"]) == (503, "not_available", "10")
            assert reply.headers["cache-control"] == "no-store"
    dead.close()

    def deadlock(_: str) -> bool:
        raise DeadlockDetected("two changes waited for each other")
    monkeypatch.setattr(main, "closed_for_maintenance", deadlock)
    assert browser().post("/tasks/next").status_code == 500


def test_what_every_reply_carries() -> None:
    p, admin = Phone(), Person("admin")
    for path in ("/elections", "/audit", "/healthz", "/openapi.json", "/nope", "/"):
        assert p.web.get(path).headers["x-content-type-options"] == "nosniff", path
    for web, path in ((p.web, "/leaders"), (p.web, "/nope"), (admin.web, "/admin/overview"), (admin.web, "/staff/sessions")):
        assert "no-store" in web.get(path).headers["cache-control"], path
    assert p.web.get("/docs").status_code == p.web.get("/redoc").status_code == 404
    schema = p.web.get("/openapi.json").json()
    assert set(schema["components"]["schemas"]["Problem"]["required"]) <= set(p.web.get("/nope").json())
    assert "HTTPValidationError" not in json.dumps(schema)
    replies = [how["responses"] for ways in schema["paths"].values() for how in ways.values()]
    assert all("application/problem+json" in r["default"]["content"] for r in replies)


def test_times_are_utc_whatever_the_server_uses() -> None:
    with db.tx() as c:
        assert c.execute("SHOW timezone").fetchone() == {"TimeZone": "UTC"}
