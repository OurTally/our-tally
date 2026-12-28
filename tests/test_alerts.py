"""Alerts to a webhook: one for each problem, one when it is over, and nothing private in them."""
import logging
from typing import Any

import httpx
import pytest
from health_kit import SECRET, Hook, clean, hook, job, no_database, sql, version

from app import health, watch
from app.config import settings

__all__ = ["clean", "hook"]


def test_one_alert_then_one_recovery(hook: Hook) -> None:
    late = job(version(), age="45 minutes")
    watch.check()
    watch.check()
    [text] = hook.texts()
    assert "Jobs in first_pass have waited more than 30 minutes." in text and "What to do: " in text
    sql("UPDATE procrastinate_events SET at = now() - interval '28 minutes' WHERE job_id = %s", late)
    watch.check()  # just under the limit is not yet well again
    assert hook.texts() == []
    sql("UPDATE procrastinate_events SET at = now() WHERE job_id = %s", late)
    watch.check()
    watch.check()
    assert hook.texts() == ["OurTally\nOK AGAIN: waiting in first_pass."]


def test_ai_on_hold(hook: Hook) -> None:
    """A pause runs out by itself. It is over only when the jobs it put off have run."""
    waits = job(version(age="1 minute"))
    sql("UPDATE procrastinate_jobs SET scheduled_at = now() + interval '5 minutes' WHERE id = %s", waits)
    sql("""INSERT INTO settings (key, value) VALUES ('ai_paused',
        jsonb_build_object('why', 'no credit', 'until', now() + interval '15 minutes'))""")
    assert health.status()["ai"]["on_hold"] == "no credit"
    watch.check()
    [text] = hook.texts()
    assert "PROBLEM: AI reading is on hold." in text
    sql("UPDATE settings SET value = value || jsonb_build_object('until', now()) WHERE key = 'ai_paused'")
    watch.check()
    assert hook.texts() == []
    sql("DELETE FROM procrastinate_jobs WHERE id = %s", waits)
    watch.check()
    assert hook.texts() == ["OurTally\nOK AGAIN: AI reading."]


def test_a_dead_database_is_one_alert_and_hides_no_other(hook: Hook, monkeypatch: pytest.MonkeyPatch) -> None:
    late = job(version(), age="45 minutes")
    watch.check()
    hook.texts()
    with monkeypatch.context() as m:
        no_database(m)
        assert not health.alive()
        watch.check()
        watch.check()
        [text] = hook.texts()
        assert text.count("\n") == 1 and "PROBLEM: The database does not answer" in text
    watch.check()
    assert hook.texts() == ["OurTally\nOK AGAIN: database."]  # the late job is still late, so nothing about it
    sql("DELETE FROM procrastinate_jobs WHERE id = %s", late)


def test_dead_storage(hook: Hook, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "s3_endpoint", "http://127.0.0.1:1")
    watch.check()
    [text] = hook.texts()
    assert "The storage for form photos does not answer." in text


def test_two_copies_send_once(hook: Hook, monkeypatch: pytest.MonkeyPatch) -> None:
    job(version(), age="45 minutes")
    real = watch.send

    def slow(text: str) -> bool:
        watch.check()  # a second copy starts while the first is still sending
        return real(text)

    monkeypatch.setattr(watch, "send", slow)
    watch.check()
    watch.check()
    assert len(hook.texts()) == 1


@pytest.mark.parametrize("answer", [httpx.ConnectTimeout("no"), httpx.Response(500), httpx.Response(302, headers={"location": "http://127.0.0.1"})])
def test_a_failed_webhook_stops_nothing_and_is_tried_again(hook: Hook, answer: Any, caplog: pytest.LogCaptureFixture) -> None:
    job(version(), age="45 minutes")
    hook.answer = answer
    watch.check()
    assert len(hook.texts()) == 1  # and the redirect was not followed
    assert SECRET not in "".join(r.getMessage() for r in caplog.records if r.name == "ourtally.watch")
    hook.answer = httpx.Response(200)
    watch.check()
    watch.check()
    assert len(hook.texts()) == 1


@pytest.mark.parametrize("address", ["", "http://hooks.example.com/x", "https://127.0.0.1/x", "https://[::1]/x", "https://10.0.0.8/x",
                                     "https://169.254.169.254/x", "https://localhost/x", "https://no-such-host.invalid/x", "https://["])
def test_only_public_https_addresses(hook: Hook, monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    monkeypatch.setenv("ALERT_WEBHOOK", address)
    assert not watch.send("x") and hook.asked == []


def test_a_name_with_one_private_address_is_refused(hook: Hook) -> None:
    hook.addresses = ["93.184.216.34", "10.0.0.8"]
    assert not watch.send("x") and hook.asked == []


def test_it_connects_to_the_address_it_checked(hook: Hook) -> None:
    for hook.addresses, host in ((["93.184.216.34"], "93.184.216.34"), (["2606:2800:220:1::1"], "2606:2800:220:1::1")):
        assert watch.send("x")
        asked = hook.asked.pop()
        assert asked.url.host == host and asked.headers["host"] == "hooks.example.com"
        assert asked.extensions["sni_hostname"] == "hooks.example.com"


def test_alerts_hold_nothing_private(hook: Hook, caplog: pytest.LogCaptureFixture) -> None:
    """Everything wrong at once. The words are fixed, so no value from the database can be in them."""
    caplog.set_level(logging.INFO, logger="ourtally.watch")
    everything: dict[str, float | None] = dict.fromkeys(watch.LIMITS, 987654321.0)
    bad = watch.problems(everything, set())
    assert bad == set(watch.LIMITS)
    text = watch.message(set(), bad)
    assert "987654321" not in text and SECRET not in text and settings.s3_secret_key not in text
    assert text.count("PROBLEM: ") == text.count(" What to do: ") == len(watch.LIMITS)
