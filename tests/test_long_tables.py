"""A station table too long for one answer, asked part by part from a server that streams and may break off."""
import base64
import json
import time
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

import httpx
import pytest
from worker_kit import ONE, STRONG, TWO, Place, one, place

from app import storage
from app.config import settings
from app.db import Row, tx
from app.workers import first_pass, openrouter, second_pass
from app.workers.stream import joined

__all__ = ["place"]
PARTS = 3


class Server(ThreadingHTTPServer):
    daemon_threads = True
    wait = 0.0  # seconds before it breaks off

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.breaks: Counter[tuple[str, int]] = Counter()  # how often (model, part) breaks off
        self.wrong: set[tuple[str, int]] = set()  # who reads a number of which part differently
        self.asked: Counter[tuple[str, int]] = Counter()
        self.only_totals = False  # the last part has no stations

    def answer(self, model: str, part: int) -> str:
        votes = ["7" if (model, part) in self.wrong else "6", "4"]
        rows = [{"code": f"0040190094030{part}{i}", "registered": "200", "votes": votes, "valid": "10", "rejected": "0"} for i in (1, 2)]
        total = {"registered": "1,200", "votes": ["36", "24"], "valid": "60", "rejected": "0"}
        if self.only_totals:
            rows, total = [] if part == PARTS - 1 else rows, {"registered": "800", "votes": ["24", "16"], "valid": "40", "rejected": "0"}
        return json.dumps({"rows": rows} | ({"total": total} if part == PARTS - 1 else {}))


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"

    def send(self, text: str) -> None:
        self.wfile.write(f"{len(text):x}\r\n{text}\r\n".encode())
        self.wfile.flush()

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        [picture] = [p["image_url"]["url"] for p in body["messages"][0]["content"] if p["type"] == "image_url"]
        key = body["model"], int(base64.b64decode(picture.split(",")[1])[-1:])
        self.server.asked[key] += 1
        assert body["stream"] and ('"total"' in json.dumps(body["response_format"])) == (key[1] == PARTS - 1)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("transfer-encoding", "chunked")  # so that closing early is a broken connection
        self.end_headers()
        text = self.server.answer(*key)
        host = body["provider"]["only"][0].split("/")[0]
        half = {"model": body["model"], "provider": host, "choices": [{"delta": {"content": text[:40]}}]}
        self.send(f": OPENROUTER PROCESSING\n\ndata: {json.dumps(half)}\n\n")
        if self.server.breaks[key]:
            self.server.breaks[key] -= 1
            end = time.monotonic() + self.server.wait
            while time.monotonic() < end:
                self.send(": OPENROUTER PROCESSING\n\n")
                time.sleep(0.5)
            self.close_connection = True
            return
        rest = {"choices": [{"delta": {"content": text[40:]}}]}
        usage = {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001}}
        self.send(f"data: {json.dumps(rest)}\n\ndata: {json.dumps(usage)}\n\ndata: [DONE]\n\n")
        self.send("")

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    with Server() as s:
        Thread(target=s.serve_forever, daemon=True).start()
        monkeypatch.setattr(openrouter, "client", httpx.Client(base_url=f"http://127.0.0.1:{s.server_port}"))
        monkeypatch.setattr(settings, "openrouter_api_key", "secret-key")
        yield s
        s.shutdown()


def read(place: Place) -> tuple[Row, int, int]:
    """Every step of a long table: the version, its rows, and the calls whose cost we do not know."""
    keys = [f"derived/test/part-{i}" for i in range(PARTS)]
    for k in keys:
        storage.put(k, k.encode(), "image/jpeg")
    version = place.ready("36B", tables=keys)
    first_pass.step(version, 1)
    with tx() as c:
        status = one(c, "SELECT votes_status AS s, prep FROM form_versions WHERE id = %s", version)
    if status["prep"].get("read_original"):
        first_pass.step(version, 1)
        second_pass.step(version, 1)
    with tx() as c:
        return (one(c, "SELECT * FROM form_versions WHERE id = %s", version),
                one(c, "SELECT count(*) AS n FROM derived_rows WHERE version_id = %s", version)["n"],
                one(c, "SELECT count(*) AS n FROM costs WHERE version_id = %s AND billed_to = 'unknown'", version)["n"])


def test_the_parts_become_one_table(place: Place, server: Server) -> None:
    v, rows, unknown = read(place)
    assert (rows, unknown, v["flags"], v["failed_reason"]) == (7, 0, [], None)
    assert server.asked == {(m, p): 1 for m in (ONE, TWO) for p in range(PARTS)}


def test_the_last_part_may_hold_only_the_totals(place: Place, server: Server) -> None:
    """The Form 35B of Mbeere North, 27 November 2025, has exactly 40 stations on its last page."""
    server.only_totals = True
    v, rows, _ = read(place)
    assert (rows, v["flags"], v["failed_reason"]) == (5, [], None) and max(server.asked.values()) == 1


def test_a_broken_part_is_asked_once_more_and_the_others_are_not_paid_again(place: Place, server: Server) -> None:
    server.breaks[ONE, 1] = 1
    _, rows, unknown = read(place)
    assert (rows, unknown) == (7, 1)
    assert server.asked == {(m, p): 1 for m in (ONE, TWO) for p in range(PARTS)} | {(ONE, 1): 2}


def test_a_part_that_keeps_breaking_goes_to_the_third_model(place: Place, server: Server) -> None:
    server.breaks[ONE, 1] = 99
    _, rows, unknown = read(place)
    assert (rows, unknown) == (7, 2)
    assert server.asked[ONE, 1] == 2 and [k for k in server.asked if k[0] == STRONG] == [(STRONG, 1)]


def test_only_the_part_read_differently_is_read_again(place: Place, server: Server) -> None:
    server.wrong = {(TWO, 2)}
    _, rows, _ = read(place)
    assert rows == 7 and {k for k in server.asked if k[0] == STRONG} == {(STRONG, 2)}
    assert max(server.asked.values()) == 1


def test_when_every_call_breaks_nothing_is_saved_and_the_calls_end(place: Place, server: Server) -> None:
    server.breaks.update({(m, p): 99 for m in (ONE, TWO, STRONG) for p in range(PARTS)})
    v, rows, _ = read(place)
    assert rows == 0 and v["failed_reason"] and max(server.asked.values()) == 2


def test_a_stream_without_its_end_is_no_answer() -> None:
    start = b': X\n\ndata: {"model": "m", "choices": [{"delta": {"content": "{}"}}]}\n\n'
    end = b'data: {"choices": [], "usage": {"cost": 1}}\n\ndata: [DONE]\n\n'
    assert joined(start) is None and joined(b": X\n\n") is None and joined(start + end[:20]) is None
    assert joined(start + b'data: {"error": {"code": 502}, "choices": []}\n\n') is None, "it may be charged"
    whole = joined(start + end)
    assert whole and whole["choices"] == [{"message": {"content": "{}"}}] and whole["model"] == "m"
