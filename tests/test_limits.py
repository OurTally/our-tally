from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi import HTTPException, Request

from app import abuse, limits, sessions
from app.db import tx


def call(ip: str, agent: str = "Mozilla/5.0 (Linux; Android 11; X) Mobile") -> Request:
    scope: dict[str, Any] = {"type": "http", "client": (ip, 1), "headers": [(b"user-agent", agent.encode())]}
    return Request(scope)


def allowed(action: str, ip: str, phone: str | None) -> bool:
    try:
        limits.limit(action, call(ip), phone)
        return True
    except HTTPException as e:
        assert e.status_code == 429 and e.headers and int(e.headers["Retry-After"]) > 0
        return False


def test_a_phone_is_stopped_even_when_it_changes_network_or_asks_all_at_once() -> None:
    with ThreadPoolExecutor(10) as pool:
        tries = list(pool.map(lambda n: allowed("report", f"10.0.0.{n}", "one-phone"), range(25)))
    assert sum(tries) == limits.LIMITS["report"][0]


def test_new_cookies_do_not_escape_the_network_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(limits.LIMITS, "flag", (10, 4, 3600))
    assert sum(allowed("flag", "10.9.9.9", f"cookie-{n}") for n in range(12)) == 4
    assert allowed("flag", "10.9.9.8", "someone-else")


def test_no_address_is_stored_and_one_ipv6_home_is_one_network() -> None:
    limits.limit("skip", call("2001:db8:1:2::5"), None)
    assert limits.network(call("2001:db8:1:2::5")) == limits.network(call("2001:db8:1:ffff:9::1"))
    assert limits.network(call("2001:db8:1::5")) != limits.network(call("2001:db8:2::5"))
    assert limits.network(call("::ffff:10.0.0.1")) == limits.network(call("10.0.0.1")) != limits.network(call("10.0.0.2"))
    with tx() as c:
        assert not c.execute("SELECT 1 FROM rate_limits WHERE who LIKE '%%10.%%' OR who LIKE '%%2001%%'").fetchall()


def test_behind_a_proxy_only_its_own_header_says_who_the_visitor_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise one person could look like many networks, and agree with their own answers."""
    direct = limits.network(call("10.0.0.1"))
    monkeypatch.setattr(limits.settings, "client_ip_header", "CF-Connecting-IP")
    said = lambda **headers: limits.network(Request({"type": "http", "client": ("10.9.9.9", 1), "headers": [
        (k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]}))
    assert said(cf_connecting_ip="10.0.0.1") == said(cf_connecting_ip="10.0.0.1", x_forwarded_for="10.0.0.7") == direct
    assert said(x_forwarded_for="10.0.0.1") == said(x_forwarded_for="10.0.0.2") == said(cf_connecting_ip="made up")


def test_a_visit_continues_until_a_quiet_spell_or_a_new_network() -> None:
    with tx() as c:
        c.execute("INSERT INTO helpers (id, cookie_sha) VALUES ('hlp_s', 'cookie-s')")
        first = sessions.touch(c, call("10.1.1.1"), "hlp_s")
        assert sessions.touch(c, call("10.1.1.1"), "hlp_s") == first
        assert sessions.touch(c, call("10.1.1.2"), "hlp_s") != first
        c.execute("UPDATE helper_sessions SET last_seen_at = now() - interval '31 minutes'")
        assert sessions.touch(c, call("10.1.1.1"), "hlp_s") != first
        rows = c.execute("SELECT * FROM helper_sessions WHERE helper_id = 'hlp_s'").fetchall()
        assert len(rows) == 3 and rows[0]["device"] == "Android phone" and "10.1" not in str(rows)
        c.execute("UPDATE helper_sessions SET last_seen_at = now() - interval '91 days' WHERE id = %s", (first,))
        sessions.forget_old(c)
        left = c.execute("SELECT count(*) AS n FROM helper_sessions WHERE helper_id = 'hlp_s'").fetchone()
        assert left and left["n"] == 2


def test_one_person_with_many_cookies_stands_out_and_an_ordinary_helper_does_not() -> None:
    with tx() as c:
        for n in range(6):
            c.execute("INSERT INTO helpers (id, cookie_sha) VALUES (%s, %s)", (f"hlp_many{n}", f"many{n}"))
            sessions.touch(c, call("10.7.7.7", "same browser"), f"hlp_many{n}")
        c.execute("INSERT INTO helpers (id, cookie_sha, known_right, known_wrong) VALUES ('hlp_ok', 'ok', 30, 1)")
        sessions.touch(c, call("10.7.7.7", "another browser"), "hlp_ok")
        c.execute("INSERT INTO helpers (id, cookie_sha, known_right, known_wrong) VALUES ('hlp_bad', 'bad', 4, 6)")
        sessions.touch(c, call("10.8.8.8"), "hlp_bad")
        found = {r["helper_id"]: r["signals"] for r in abuse.suspects(c, limit=10_000) if r["helper_id"].startswith(("hlp_many", "hlp_ok", "hlp_bad"))}
    assert {f"hlp_many{n}" for n in range(6)} | {"hlp_bad"} == set(found)
    assert found["hlp_bad"] == ["fails_known_items"] and found["hlp_many0"] == ["many_cookies_one_browser"]
