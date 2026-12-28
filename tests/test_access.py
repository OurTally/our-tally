"""Tokens, limits and refusals, before any route runs."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import asyncio
import csv
import hashlib
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from public_site import Site, account, auth, form_of, fresh_answers, mark, our_address, roomy_limits, sql, web
from public_site import open_site as site

from app import derived, health, limits, storage
from app.main import app
from app.routes import open_data


def test_tokens(web: TestClient, account: tuple[str, str], auth: dict[str, str]) -> None:
    grant = {"grant_type": "client_credentials"}
    form = web.post("/oauth/token", data={**grant, "client_id": account[0], "client_secret": account[1]})
    assert form.status_code == 200 and form.headers["cache-control"] == "no-store"
    for bad in ((account[0], "wrong"), ("nobody", account[1])):
        r = web.post("/oauth/token", data=grant, auth=bad)
        assert (r.status_code, r.json()["code"]) == (401, "invalid_client")
        assert r.headers["content-type"] == "application/problem+json"
    assert web.post("/oauth/token", data={**grant, "scope": "admin"}, auth=account).json()["code"] == "invalid_scope"
    secret, token = account[1], auth["Authorization"].split()[1]
    stored = str(sql("SELECT * FROM service_accounts") + sql("SELECT * FROM service_tokens"))
    assert secret not in stored and token not in stored


def test_a_token_needs_the_right_scope_and_expires(web: TestClient, account: tuple[str, str], auth: dict[str, str]) -> None:
    body = {"name": "x", "held_on": "2027-08-10"}
    forms_only = web.post("/oauth/token", data={"grant_type": "client_credentials", "scope": "forms:write"}, auth=account)
    r = web.put("/elections/t-scope", json=body, headers={"Authorization": f"Bearer {forms_only.json()['access_token']}"})
    assert (r.status_code, r.json()["code"]) == (403, "missing_scope")
    assert web.put("/elections/t-scope", json=body).status_code == 401
    sha = hashlib.sha256(auth["Authorization"].split()[1].encode()).hexdigest()
    sql("UPDATE service_tokens SET expires_at = now() - interval '1 second' WHERE token_sha = %s", sha)
    assert web.put("/elections/t-scope", json=body, headers=auth).json()["code"] == "invalid_token"


def test_cross_site_changes_are_refused(web: TestClient) -> None:
    def send(**headers: str) -> int:
        body = {"version_id": "ver_none", "problem": "other"}
        named = {k.replace("_", "-"): v for k, v in headers.items()}
        return int(web.post("/reports", json=body, headers=named).status_code)

    assert send(cookie="reporter=x") == 403
    assert send(cookie="reporter=x", origin="https://evil.example") == 403
    assert send(origin="null") == 403
    assert send(sec_fetch_site="cross-site") == 403
    assert send(sec_fetch_site="same-origin", origin="https://evil.example") == 403
    for near in ("https://testserver", "http://testserver:81", "http://testserver.evil.example", "testserver", "http://[bad"):
        assert send(cookie="reporter=x", origin=near) == 403, near
    assert send(cookie="reporter=x", origin="http://testserver") == 409  # let through; there is no such form


def test_limits_are_applied(web: TestClient, site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    v = site.settled()
    monkeypatch.setitem(limits.LIMITS, "report", (2, 1000, 3600))
    codes = [mark(web, v, "one phone", field=f).status_code for f in ("candidate_1", "candidate_2", "total")]
    assert codes == [200, 200, 429]
    assert mark(web, v, "another phone", field="total").status_code == 200
    monkeypatch.setitem(limits.LIMITS, "read", (1, 1, 60))
    web.get("/elections")
    r = web.get("/elections")
    assert (r.status_code, r.json()["code"]) == (429, "too_many_tries") and int(r.headers["retry-after"]) > 0
    monkeypatch.setitem(limits.LIMITS, "upload", (1, 1000, 60))
    site.upload()
    assert site.upload().status_code == 429
    monkeypatch.setitem(limits.LIMITS, "token", (1, 1, 60))
    assert web.post("/oauth/token", data={"grant_type": "client_credentials"}).status_code == 429


def test_big_bodies_are_refused_before_parsing(web: TestClient, site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    assert web.post("/reports", content=b"{" * 70_000, headers={"Origin": "http://testserver"}).status_code == 413
    assert web.post("/oauth/token", content=b"a" * 70_000).status_code == 413
    monkeypatch.setitem(limits.LIMITS, "report", (100, 1, 3600))
    codes = [web.post("/reports", json={}, headers={"Origin": "http://testserver"}).status_code for _ in range(2)]
    assert codes[1] == 429  # tries that are not valid count too


def test_images_and_downloads_have_their_own_limits(web: TestClient, site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    form = form_of(site.version(site.upload()))
    monkeypatch.setitem(limits.LIMITS, "image", (1, 1, 60))
    monkeypatch.setitem(limits.LIMITS, "export", (1, 1, 60))
    for path in (f"/forms/{form}/image", "/files/derived/a.jpg", f"/exports/{site.id}.csv"):
        web.get(path)
        r = web.get(path)
        assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    assert web.get("/elections").status_code == 200


def test_downloads_hold_no_connection_and_only_two_run_at_once(site: Site) -> None:
    from app.db import pool

    site.settled()
    file = open_data.write_csv(site.id)
    assert pool.get_stats()["pool_available"] == pool.get_stats()["pool_size"]  # the reader has not read a byte yet
    assert file.read().count(b"\n") > 8
    with open_data.EXPORTS, open_data.EXPORTS:
        assert site.web.get(f"/exports/{site.id}.csv").json()["code"] == "busy"
    assert site.web.get(f"/exports/{site.id}.csv").status_code == 200


def test_healthz_needs_the_database_but_not_the_storage(web: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any) -> Any:
        raise AssertionError("healthz must not touch storage")

    monkeypatch.setattr(storage, "client", broken)
    assert web.get("/healthz").json() == {"ok": True}
    assert web.get("/healthz", headers={"Accept": "text/html,*/*"}).json() == {"ok": True}  # opened in a browser
    monkeypatch.setattr(health, "alive", lambda: False)
    r = web.get("/healthz")
    assert (r.status_code, r.json()["code"], r.json()["detail"]) == (503, "not_available", "The database does not answer.")


def test_strange_characters_are_refused_politely(web: TestClient) -> None:
    for path in ("/forms/%00", "/results?election=%00&seat=1", "/elections/%00/seats", "/exports/%00.csv", "/stations?election=%00"):
        assert web.get(path).status_code in (404, 422), path


def test_a_large_body_is_not_read_without_a_token(web: TestClient) -> None:
    asked = []

    async def receive() -> Any:
        asked.append(1)
        return {"type": "http.request", "body": b"x" * 100_000, "more_body": True}

    sent: list[Any] = []

    async def send(m: Any) -> None:
        sent.append(m)

    for method, path in (("PUT", "/elections/t-x/polling-stations"), ("POST", "/forms")):
        scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"", "headers": [],
                 "client": ("127.0.0.1", 1), "server": ("testserver", 80), "scheme": "http", "http_version": "1.1", "root_path": ""}
        asyncio.run(app(scope, receive, send))
    assert asked == [] and [m["status"] for m in sent if "status" in m] == [401, 401]
