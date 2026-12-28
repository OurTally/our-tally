"""Invitations against the real database. The push service is faked below `requests`, so nothing leaves this machine."""
import itertools
import json
import logging
import socket
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import http_ece
import pytest
import requests
from push_kit import KEY, KEYS, PHONE_KEY, SECRET, PushService, addresses, b64, sql

from app import invitations
from app.config import settings
from app.db import Row, tx
from app.invitations import NAIROBI, push_host, run_round

number = itertools.count(1)
NOON = datetime(2027, 8, 25, 12, tzinfo=NAIROBI)


@pytest.fixture(autouse=True)
def push(monkeypatch: pytest.MonkeyPatch) -> Iterator[PushService]:
    service = PushService()
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", lambda self, request, **k: service.send(self, request, **k))
    monkeypatch.setattr(socket, "getaddrinfo", addresses("142.250.1.1"))
    monkeypatch.setattr(settings, "site_url", "https://ourtally.example")
    sql("DELETE FROM invitations")
    sql("UPDATE claims SET session_id = NULL")  # other tests may have run before
    sql("DELETE FROM helper_sessions")
    sql("UPDATE helpers SET push = NULL")
    sql("UPDATE tasks SET state = 'cancelled' WHERE state = 'open'")
    sql("UPDATE elections SET status = 'closed'")
    sql("UPDATE settings SET value = 'true' WHERE key = 'invitations_on'")
    yield service


def phone(endpoint: str = "", keys: Row = KEYS, suspended: bool = False, **quiet: Any) -> str:
    """An opted-in phone. Returns its push address."""
    n = next(number)
    endpoint = endpoint or f"https://fcm.googleapis.com/fcm/send/{n}"
    hours = {"quiet_from": "22:00:00", "quiet_to": "07:00:00", "per_day": 2, **quiet}
    sql("INSERT INTO helpers (cookie_sha, trusted, suspended, push, quiet) VALUES (%s, true, %s, %s, %s)",
        f"cookie {n}", suspended, json.dumps({"endpoint": endpoint, "keys": keys}), json.dumps(hours))
    return endpoint


def work(tasks: int, kind: str = "number", needed: int = 3) -> None:
    n = next(number)
    sql("""WITH v AS (INSERT INTO form_versions (sha256, storage_key, media_type, bytes, source_url, fetched_at)
             VALUES (%s, 'k', 'image/jpeg', 1, 'u', now()) RETURNING id)
           INSERT INTO tasks (version_id, kind, field, reason, priority, answers_needed, max_answers)
           SELECT v.id, %s, 'candidate_' || i, 'doubt', 1, %s, 9 FROM v, generate_series(1, %s) i""", f"{n:064x}", kind, needed, tasks)


def text_of(request: requests.PreparedRequest) -> str:
    return str(http_ece.decrypt(request.body, private_key=PHONE_KEY, auth_secret=SECRET, version="aes128gcm").decode())


def hours(number: float) -> timedelta:
    return timedelta(hours=number)


def test_a_thousand_tasks_send_one_short_message_per_person(push: PushService) -> None:
    phones = [phone() for _ in range(200)]
    work(1000)                      # 1,000 x 3 answers x 15 seconds = 150 visits of 5 minutes
    assert run_round(KEY, NOON) == {"sent": 150}
    assert {text_of(r) for r in push.requests} == {"1,000 numbers need checking. Can you help for 5 minutes?"}
    first = push.take()
    assert run_round(KEY, NOON + timedelta(minutes=5)) == {"sent": 50}  # nobody came: the others are asked
    second = push.take()
    assert sorted(first + second) == sorted(phones)
    assert not run_round(KEY, NOON + timedelta(minutes=10))


def test_the_group_is_random_and_leaves_out_people_already_helping(push: PushService) -> None:
    phones = [phone() for _ in range(40)]
    work(1, needed=3)
    groups = set()
    for _ in range(5):
        run_round(KEY, NOON)
        groups.add(frozenset(push.take()))
        sql("DELETE FROM invitations")
    assert {len(g) for g in groups} == {3} and len(groups) > 1
    sql("""INSERT INTO helper_sessions (helper_id, network_sha, wide_sha, agent_sha, device, last_seen_at)
           SELECT id, 'n', 'w', 'a', 'd', %s FROM helpers WHERE push->>'endpoint' = ANY(%s)""", NOON, phones[:2])
    assert run_round(KEY, NOON) == {"sent": 1}
    assert push.take()[0] not in phones[:2]


def test_nothing_is_sent_without_work_or_when_switched_off(push: PushService) -> None:
    phone()
    phone(suspended=True)
    assert not run_round(KEY, NOON)
    work(50)
    sql("UPDATE settings SET value = 'false' WHERE key = 'invitations_on'")
    assert not run_round(KEY, NOON)
    sql("UPDATE settings SET value = 'true' WHERE key = 'invitations_on'")
    assert run_round(KEY, NOON) == {"sent": 1}  # not the suspended one


@pytest.mark.parametrize(("results", "chosen", "expected"), [(False, 2, 2), (False, 4, 2), (True, 4, 4), (True, 2, 2), (True, 1, 1)])
def test_messages_a_day(push: PushService, results: bool, chosen: int, expected: int) -> None:
    day = NOON.date() - timedelta(days=1)
    if results:
        sql("INSERT INTO elections (id, name, held_on, status) VALUES (%s, 'E', %s, 'open')", f"invite-{next(number)}", day)
    address = phone(per_day=chosen, quiet_from="00:00:00", quiet_to="00:00:00", nights=True)
    work(100)
    midnight = NOON.replace(hour=0)
    for minute in range(0, 24 * 60, 5):
        run_round(KEY, midnight + timedelta(minutes=minute))
    assert len(push.take()) == expected
    # A new cookie on the same phone gets no extra messages, and a new day starts again.
    sql("UPDATE helpers SET push = NULL WHERE push->>'endpoint' <> %s", address)
    phone(address, per_day=chosen, quiet_from="00:00:00", quiet_to="00:00:00", nights=True)
    run_round(KEY, midnight + hours(23.99))
    assert push.take() == []
    run_round(KEY, midnight + hours(24 + 9))
    assert push.take() == [address]


@pytest.mark.parametrize(("quiet", "allowed"), [
    ({}, range(7, 22)),
    ({"quiet_from": "12:00:00", "quiet_to": "14:00:00"}, [*range(7, 12), *range(14, 22)]),  # as well as the night
    ({"quiet_from": "20:00:00", "quiet_to": "09:00:00"}, range(9, 20)),
    ({"quiet_from": "12:00:00", "quiet_to": "14:00:00", "nights": True}, [*range(12), *range(14, 24)]),
])
def test_quiet_hours(push: PushService, quiet: Row, allowed: Any) -> None:
    phone(**quiet)
    work(1)
    sent = set()
    for hour in range(24):
        sql("DELETE FROM invitations")
        if run_round(KEY, NOON.replace(hour=hour)):
            sent.add(hour)
    assert sent == set(allowed)


def test_no_message_can_arrive_after_quiet_hours_begin(push: PushService) -> None:
    phone()
    work(1)
    assert not run_round(KEY, NOON.replace(hour=21, minute=30))
    assert run_round(KEY, NOON.replace(hour=21, minute=29)) == {"sent": 1}
    assert invitations.SEND_FOR + int(push.requests[0].headers["ttl"]) < 30 * 60


def test_two_copies_do_not_send_twice(push: PushService) -> None:
    for _ in range(30):
        phone()
    work(4, needed=5)               # 5 people
    with ThreadPoolExecutor(1) as other:
        with tx() as c:
            _, chosen = invitations.choose(c, NOON)
            second = other.submit(run_round, KEY, NOON + timedelta(seconds=1))
            with pytest.raises(TimeoutError):
                second.result(timeout=1)  # it waits until the first copy has saved whom it invited
        assert len(chosen) == 5 and second.result() == {}
    assert push.requests == []


def test_gone_subscriptions_are_deleted(push: PushService) -> None:
    ok, gone, missing, busy = (phone() for _ in range(4))
    bad_keys = phone(keys={"p256dh": "a", "auth": "b"})
    push.status = {gone: 410, missing: 404, busy: 503}
    work(100)
    assert run_round(KEY, NOON) == {"sent": 1, "gone": 3, "failed": 1}
    assert bad_keys not in push.take()
    left = sql("SELECT push->>'endpoint' AS e FROM helpers WHERE push IS NOT NULL")
    assert {r["e"] for r in left} == {ok, busy}


@pytest.mark.parametrize("bad", [
    "http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://169.254.169.254/x", "https://[::1]/x", "https://localhost/x",
    "https://fcm.googleapis.com.evil.example/x", "https://evilpush.apple.com/x", "https://fcm.googleapis.com:8443/x",
    "https://fcm.googleapis.com@evil.example/x", "https://evil.example\\@fcm.googleapis.com/x", "https://fcm.googleapis.com/x\n",
])
def test_other_addresses_are_never_contacted(push: PushService, bad: str) -> None:
    assert push_host(bad) is None
    phone(bad)
    work(10)
    assert run_round(KEY, NOON) == {"gone": 1}
    assert push.requests == []


def test_real_push_services_are_allowed() -> None:
    for host in ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com", "wns2-par02p.notify.windows.com"):
        assert push_host(f"https://{host}/wpush/v2/gAAA_a-b:c=?token=x%2f") == host


@pytest.mark.parametrize("ip", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "::1", "fd00::1", "::ffff:10.0.0.5"])
def test_a_push_host_with_a_private_address_is_not_contacted(push: PushService, monkeypatch: pytest.MonkeyPatch, ip: str) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", addresses("142.250.1.1", ip))
    phone()
    work(10)
    assert run_round(KEY, NOON) == {"failed": 1}
    assert push.requests == []


def test_redirects_are_not_followed(push: PushService) -> None:
    address = phone()
    push.status = {address: 307}
    work(10)
    assert run_round(KEY, NOON) == {"failed": 1}
    assert push.take() == [address]


def test_keys_and_addresses_are_not_logged(push: PushService, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    secret = b64(KEY.private_key.private_numbers().private_value.to_bytes(32, "big"))
    monkeypatch.setattr(settings, "vapid_private_key", secret)
    phone()
    push.status = {phone(): 500}
    work(100)
    assert run_round(invitations.load_key(), NOON) == {"sent": 1, "failed": 1}
    assert secret not in caplog.text and "fcm/send" not in caplog.text
    monkeypatch.setattr(settings, "vapid_private_key", "not-a-key-but-secret")
    with pytest.raises(SystemExit) as stopped:
        invitations.load_key()
    assert "not-a-key" not in str(stopped.value) and stopped.value.__suppress_context__
