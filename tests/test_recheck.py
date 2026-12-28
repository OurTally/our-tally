"""Comparing our files with the ones on IEBC's site. A fake site answers; nothing leaves this machine."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from public_site import Site, account, auth, fresh_answers, our_address, photo, roomy_limits, site, sql, web

from app import recheck


class Source:
    def __init__(self) -> None:
        self.files: list[httpx.Response] = []
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        return self.files.pop(0)


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch) -> Iterator[Source]:
    fake = Source()
    monkeypatch.setattr(recheck, "client", httpx.Client(transport=httpx.MockTransport(fake), follow_redirects=False))
    monkeypatch.setattr(recheck, "APART", 0)
    sql("DELETE FROM procrastinate_jobs")
    sql("DELETE FROM rate_limits WHERE action LIKE 'recheck%%'")
    sql("SET LOCAL session_replication_role = replica; UPDATE sightings SET seen_at = now() - interval '2 days'")  # insert only
    sql("UPDATE settings SET value = 'true' WHERE key = 'recheck_sources_on'")
    yield fake
    sql("UPDATE settings SET value = 'false' WHERE key = 'recheck_sources_on'")
    sql("UPDATE settings SET value = 'true' WHERE key = 'uploads_on'")


def later() -> dict[str, object]:
    return dict(sql("SELECT args FROM procrastinate_jobs WHERE task_name = 'look_again' AND status = 'todo'")[0]["args"])


def uploads_on() -> bool:
    return bool(sql("SELECT value FROM settings WHERE key = 'uploads_on'")[0]["value"])


def last(action: str) -> int:
    return int(sql("SELECT count(*) AS n FROM audit_log WHERE action = %s", action)[0]["n"])


def test_nothing_is_fetched_while_it_is_off(site: Site, source: Source) -> None:
    site.upload()
    sql("UPDATE settings SET value = 'false' WHERE key = 'recheck_sources_on'")
    recheck.recheck_sources(0)
    assert source.asked == []


def test_a_file_that_was_never_there_stops_uploads(site: Site, source: Source) -> None:
    site.upload()
    theirs = photo()
    source.files = [httpx.Response(200, content=theirs), httpx.Response(200, content=theirs)]
    recheck.recheck_sources(0)
    assert uploads_on()  # one look is not enough
    with pytest.raises(recheck.SourceMismatch):
        recheck.look_again(**later())  # type: ignore[arg-type]
    assert not uploads_on() and last("source_mismatch") == 1
    assert site.upload().json()["code"] == "uploads_paused"


def test_a_made_up_replacement_of_a_real_file_stops_uploads(site: Site, source: Source) -> None:
    real = photo()
    site.upload(data=real)
    site.upload(minutes=5)
    source.files = [httpx.Response(200, content=real), httpx.Response(200, content=real)]
    recheck.recheck_sources(0)
    with pytest.raises(recheck.SourceMismatch):
        recheck.look_again(**later())  # type: ignore[arg-type]
    assert not uploads_on()


def test_a_replaced_file_is_only_a_question(site: Site, source: Source) -> None:
    site.upload()
    before = last("source_question")
    source.files = [httpx.Response(200, content=photo()), httpx.Response(200, content=photo())]
    recheck.recheck_sources(0)
    recheck.look_again(**later())  # type: ignore[arg-type]
    assert uploads_on() and last("source_question") == before + 1


@pytest.mark.parametrize("reply", [
    httpx.Response(302, headers={"location": "https://evil.example/x.jpg"}), httpx.Response(403),
    httpx.Response(200, content=b"<html>Are you a robot?</html>"), httpx.Response(200, content=b"\xff\xd8\xff" + bytes(16 * 1024 * 1024))])
def test_anything_but_the_file_ends_the_round(site: Site, source: Source, reply: httpx.Response) -> None:
    site.upload()
    site.upload("004019009403002")
    source.files = [reply]
    recheck.recheck_sources(0)
    assert len(source.asked) == 1 and source.asked[0].startswith("https://forms.iebc.or.ke/")
    assert sql("SELECT 1 FROM procrastinate_jobs WHERE task_name = 'look_again'") == [] and uploads_on()


def test_two_workers_take_turns_and_hold_no_transaction(site: Site, source: Source, monkeypatch: pytest.MonkeyPatch) -> None:
    for code in ("004019009403001", "004019009403002"):
        site.upload(code)
    asked: list[tuple[float, float]] = []
    open_for_long: list[int] = []

    def slow(request: httpx.Request) -> httpx.Response:
        start = time.monotonic()
        time.sleep(0.7)
        open_for_long.append(sql("""SELECT count(*) AS n FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()
                                    AND state LIKE 'idle in transaction%%' AND state_change < now() - interval '0.5 seconds'""")[0]["n"])
        asked.append((start, time.monotonic()))
        return httpx.Response(200, content=photo())

    monkeypatch.setattr(recheck, "client", httpx.Client(transport=httpx.MockTransport(slow)))
    monkeypatch.setattr(recheck, "APART", 1.5)
    sightings = [r["id"] for r in sql("SELECT id FROM sightings ORDER BY id DESC LIMIT 2")]

    def worker(sighting: int) -> None:
        for _ in range(40):  # the queue brings back a look that got no turn; here at once
            recheck.look_again(sighting, "0" * 64, 1)
            if not sql("DELETE FROM procrastinate_jobs WHERE task_name = 'look_again' AND args->>'sighting_id' = %s RETURNING id", str(sighting)):
                return
            time.sleep(0.1)

    before = last("source_question")
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(worker, sightings))
    (first, done), (second, _) = sorted(asked)
    assert len(asked) == 2 and second >= done and second - first >= 1.45
    assert open_for_long == [0, 0] and last("source_question") == before + 2


def test_a_dead_worker_blocks_nothing_and_a_late_one_saves_nothing(site: Site, source: Source) -> None:
    site.upload()
    recheck.take_turn()  # this worker dies now
    recheck.recheck_sources(0)
    assert source.asked == []
    sql("UPDATE rate_limits SET until = now() - interval '1 second' WHERE action = 'recheck turn'")

    def takes_too_long(request: httpx.Request) -> httpx.Response:
        sql("UPDATE rate_limits SET until = now() - interval '1 second' WHERE action = 'recheck turn'")
        recheck.take_turn()  # so another worker goes
        return httpx.Response(200, content=photo())

    recheck.client = httpx.Client(transport=httpx.MockTransport(takes_too_long))  # put back by `source`
    recheck.recheck_sources(0)
    assert sql("SELECT 1 FROM procrastinate_jobs WHERE task_name = 'look_again'") == []
