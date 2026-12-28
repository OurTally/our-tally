"""Counting shared links: totals only, for staff only."""
from typing import Any

import pytest
from crowd_kit import sql
from fastapi.testclient import TestClient

from app import limits
from app.main import app
from app.staff_sessions import need_staff


@pytest.fixture
def web() -> Any:
    sql("DELETE FROM shared_links")
    sql("DELETE FROM rate_limits WHERE action = 'shared'")
    yield TestClient(app)
    app.dependency_overrides.clear()


def send(web: TestClient, **body: str) -> int:
    return int(web.post("/shared", json=body).status_code)


def test_only_totals_are_kept(web: TestClient) -> None:
    for kind, step in (("level", "opened"), ("level", "opened"), ("level", "started"), ("plain", "started")):
        assert send(web, kind=kind, step=step) == 204
    assert web.get("/staff/shared").status_code == 401
    app.dependency_overrides[need_staff] = lambda: {"id": "stf_test", "role": "reviewer"}
    items = web.get("/staff/shared").json()["items"]
    today = str(sql("SELECT (now() AT TIME ZONE 'Africa/Nairobi')::date AS d")[0]["d"])
    assert items == [{"day": today, "kind": "level", "opened": 2, "started": 1}, {"day": today, "kind": "plain", "opened": 0, "started": 1}]


def test_anything_else_is_refused(web: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    for body in ({"kind": "other", "step": "opened"}, {"kind": "level", "step": "left"}, {"kind": "level"},
                 {"kind": "level", "step": "opened", "from": "hlp_1"}):
        assert send(web, **body) == 422, body
    monkeypatch.setitem(limits.LIMITS, "shared", (10, 2, 3600))
    assert [send(web, kind="results", step="opened") for _ in range(3)] == [204, 204, 429]
    assert sql("SELECT kind, opened, started FROM shared_links") == [{"kind": "results", "opened": 2, "started": 0}]
