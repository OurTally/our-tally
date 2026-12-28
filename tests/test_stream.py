"""Open pages hear of new results, and find them when they then ask."""
# ruff: noqa: F401, F811
import asyncio
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from public_site import A1, A2, Site, account, auth, our_address, roomy_limits, sql
from public_site import open_site as site

from app import live, settle
from app.db import tx
from app.main import app
from app.routes import public, stream


@pytest.fixture
def web() -> TestClient:
    return TestClient(app)  # without `with`: only the real server below may watch for changes


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A real server, because the test client waits for the end of a reply."""
    monkeypatch.setattr(public, "KEEP", 30)
    public._kept.clear()
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    server.servers[0].get_loop().call_soon_threadsafe(stream.close)
    thread.join(10)
    assert not thread.is_alive()


def messages(reply: httpx.Response) -> Iterator[dict[str, Any]]:
    for line in reply.iter_lines():
        if line.startswith("data: "):
            yield json.loads(line[6:])


def votes(site: Site, server: str, number: int) -> tuple[int, int]:
    r = httpx.get(f"{server}/results", params={"election": site.id, "seat": site.seat(), "v": number}).json()
    return r["tallied"], r["number"]


def test_a_page_that_hears_of_new_results_finds_them(site: Site, server: str) -> None:
    where: dict[str, Any] = {"election": site.id, "seat": site.seat()}
    with httpx.stream("GET", f"{server}/results/stream", params=where, timeout=20) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["cache-control"] == "no-store, no-transform" and "content-length" not in r.headers
        heard = messages(r)
        first = next(heard)
        assert first == {"seat": where["seat"], "number": first["number"], "spread": 3}
        for code, tallied in ((A1, 1), (A2, 2)):
            votes(site, server, 0)  # this answer is kept, and is old a moment later
            site.settled(code)
            news = next(heard)
            assert news["number"] > first["number"]
            reply = httpx.get(f"{server}/results", params={**where, "v": news["number"]}).json()
            assert news["results"] == reply and reply["tallied"] == tallied  # the page need not ask
            assert votes(site, server, news["number"]) == (tallied, news["number"])
            first = news
    with httpx.stream("GET", f"{server}/results/stream", params=where, timeout=20) as r:
        again = next(messages(r))
        assert again["number"] == first["number"] and "results" not in again  # at once, and the same after a break
    live._numbers.clear()
    assert live.newest(where["seat"])[0] == first["number"]  # and in another process


def test_a_seat_that_never_rests_is_told_all_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    busy, now = stream.Seat("e", "mp"), time.monotonic()
    busy.waits = (5, now - 20)
    monkeypatch.setattr(stream, "seats", {1: busy})
    monkeypatch.setattr(live, "_numbers", {1: (9, now)})
    monkeypatch.setattr(public, "_kept", {("e", 1, None): (now + 99, {}, now - 10)})  # newer than 5, older than 9
    asyncio.run(stream.tell())
    assert busy.told == 5
    busy.at = 0
    asyncio.run(stream.tell())
    assert busy.told == 5
    public._kept.clear()
    asyncio.run(stream.tell())
    assert busy.told == 9


def test_a_form_that_moves_counts_for_the_seat_it_left(site: Site, server: str) -> None:
    where: dict[str, Any] = {"election": site.id, "seat": site.seat()}
    version = site.settled(A1)
    with tx() as c:
        settle.reject_version(c, version, "test", "reviewer")
        c.execute("UPDATE form_versions SET form_id = NULL, votes_status = 'received' WHERE id = %s", (version,))  # as if it went to another form
    last = sql("SELECT max(seq) AS seq FROM audit_log WHERE action = 'form_not_usable'")[0]["seq"]
    live.look(start=True)
    assert live.newest(where["seat"])[0] == last
    size = len(live._numbers)
    assert httpx.get(f"{server}/results", params={**where, "seat": 99999999}).status_code == 404
    assert len(live._numbers) == size
    live._numbers.clear()
    assert live.newest(where["seat"])[0] == last, "the same when the log is longer than what is read again at the start"


def test_messages_are_merged_and_only_about_this_seat(site: Site, server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "GAP", 4)
    monkeypatch.setattr(stream, "BEAT", 60)
    with httpx.stream("GET", f"{server}/results/stream", params={"election": site.id, "seat": site.seat()}, timeout=20) as r:
        heard = messages(r)
        next(heard)
        site.settled(A1)
        next(heard)
        began = time.monotonic()
        site.settled(A2)
        site.settled("004019009403101")
        last = next(heard)["number"]
        assert 2 < time.monotonic() - began < 8
        assert last == live.newest(site.seat())[0]


def test_the_last_message_is_sent_again_and_a_stream_ends_after_a_while(site: Site, server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "BEAT", 0.3)
    monkeypatch.setattr(stream, "LIFE", (1, 1))
    with httpx.stream("GET", f"{server}/results/stream", params={"election": site.id, "seat": site.seat()}, timeout=20) as r:
        numbers = [m["number"] for m in messages(r)]
    assert 3 <= len(numbers) <= 5 and len(set(numbers)) == 1


def test_what_is_refused(site: Site, server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    where: dict[str, Any] = {"election": site.id, "seat": site.seat()}

    def ask(**changed: Any) -> int:
        with httpx.stream("GET", f"{server}/results/stream", params={**where, **changed}) as r:
            return r.status_code

    assert (ask(), ask(seat=99999999), ask(election="nope"), ask(seat=-1), ask(seat="x")) == (200, 404, 404, 422, 422)
    assert httpx.get(f"{server}/results", params={**where, "v": 2**53}).status_code == 422
    sql("UPDATE elections SET status = 'draft' WHERE id = %s", site.id)
    stream._offices.clear()
    assert ask() == 404
    sql("UPDATE elections SET status = 'open' WHERE id = %s", site.id)
    monkeypatch.setattr(stream, "MOST", 1)
    monkeypatch.setattr(stream, "MOST_EACH", 2)
    with httpx.stream("GET", f"{server}/results/stream", params=where) as r:
        lines = r.iter_lines()  # kept: without it the page leaves
        next(lines)
        assert ask() == 503
    until = time.monotonic() + 5
    while stream.connected and time.monotonic() < until:
        time.sleep(0.05)
    assert not stream.connected and not stream.networks and not stream.seats  # a page that left leaves nothing behind
    monkeypatch.setattr(stream, "MOST_EACH", 0)
    assert ask() == 429


def test_the_server_stops_at_once_with_open_streams(site: Site, tmp_path: Any) -> None:
    said = tmp_path / "log"
    with said.open("w") as out:
        running = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", "0"], stderr=out, stdout=out, env=os.environ)
    try:
        until = time.monotonic() + 30
        while "running on" not in said.read_text() and time.monotonic() < until:
            time.sleep(0.1)
        address = said.read_text().split("running on ")[1].split()[0]
        with httpx.stream("GET", f"{address}/results/stream", params={"election": site.id, "seat": site.seat()}, timeout=20) as r:
            lines = r.iter_lines()
            next(lines)
            began = time.monotonic()
            running.send_signal(signal.SIGTERM)
            list(lines)  # ends properly, without an error
        running.wait(10)
        assert time.monotonic() - began < 3
    finally:
        running.kill()
