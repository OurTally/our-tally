"""Tells us when something breaks and when it works again: `python -m app.watch`, run every minute.

What is already known to be wrong is kept in a small file, WATCH_STATE, not in the database, so that it also works when
the database is what broke. The file is locked while in use: copies that share it never both send. It is saved only
after the message was accepted, so a message that could not be sent is tried again a minute later.
"""
import fcntl
import json
import logging
import os
import signal
import socket
from ipaddress import ip_address
from typing import NamedTuple

import httpx

from app import health
from app.db import Row, pool
from app.jobs import QUEUES

log = logging.getLogger("ourtally.watch")
client = httpx.Client(timeout=10, trust_env=False)  # follows no redirects, and uses no proxy or password file
ENOUGH_CALLS = 20    # fewer AI calls than this in an hour say nothing about the failure rate
CLEARLY_BETTER = 0.8  # a problem ends at this share of its limit, so a value near the limit does not send all the time


class Limit(NamedTuple):
    most: float  # more than this is a problem
    wrong: str
    do: str


LIMITS = {
    "database": Limit(0, "The database does not answer, or gives errors.",
                      "Check the db service, its disk space, and the log of this check. Nothing works without it."),
    "storage": Limit(0, "The storage for form photos does not answer.", "Check the storage service, its keys and its status page."),
    **{f"waiting in {q}": Limit(30, f"Jobs in {q} have waited more than 30 minutes.",
                                "Check that its worker is running, and `ai_models` in staff status. If it is only busy, start more workers.") for q in QUEUES},
    **{f"failed jobs in {q}": Limit(0, f"Jobs in {q} failed and will not be tried again.",
                                    "Read the worker's log, fix the cause, then press retry on the admin page.") for q in QUEUES},
    "AI reading": Limit(0, "AI reading is on hold.", "Check the AI account's credit and key, today's spending limit, and that AI calls are switched on."),
    "AI failures": Limit(0.2, "More than 1 in 5 AI calls failed in the last hour.",
                         "Check the AI provider's status page and the readers' log."),
    "AI spending": Limit(0.8, "AI spending today passed 80% of the daily limit.",
                         "Look for forms being read again and again. Raise the limit only if the work is real."),
    "stuck forms": Limit(0, "Some forms stopped and nothing will move them on.",
                         "Restart the workers. Staff status lists the forms: each must be put back in the queue."),
    "scraper": Limit(120, "No form has arrived for more than 2 hours, though results are expected.",
                     "Check the scraper's log. It may be blocked, or every form may already be in."),
    "work for people": Limit(720, "A number has waited more than 12 hours for people to check it.",
                             "Ask more people to help, or check that invitations are switched on."),
    "reviewer cases": Limit(1440, "A case has waited more than a day for a reviewer.", "Ask a reviewer to open the review page."),
    "backup": Limit(1560, "The last backup is more than 26 hours old.", "Check the backup's log and run one by hand."),
}


def measure(s: Row) -> dict[str, float | None]:
    """A value for each limit. None: we cannot tell now, so what we last said still stands."""
    found: dict[str, float | None] = dict.fromkeys(LIMITS)
    found |= {"database": not s["database"], "storage": not s["storage"]}
    if not s["database"]:
        return found
    for q in s["queues"]:
        late = 0 if q["at_its_limit"] else q["oldest_minutes"] or 0  # busy at the speed we chose: see minutes_to_empty
        found |= {f"waiting in {q['queue']}": late, f"failed jobs in {q['queue']}": q["failed"]}
    ai, people = s["ai"], s["people"]
    return found | {
        # A pause ends by itself, and starts again if the next call fails too. Until the waiting jobs ran, we cannot tell.
        "AI reading": 1 if ai["on_hold"] else None if any(q["put_off"] for q in s["queues"]) else 0,
        "AI failures": ai["failed_last_hour"] / ai["calls_last_hour"] if ai["calls_last_hour"] >= ENOUGH_CALLS else None,
        "AI spending": ai["usd_today"] / ai["usd_limit"] if ai["usd_limit"] else 0,
        "stuck forms": s["forms"]["stuck"],
        "scraper": s["scraper"]["quiet_minutes"],
        "work for people": people["oldest_task_minutes"] or 0,
        "reviewer cases": people["oldest_case_minutes"] or 0,
        "backup": s["backup"]["last_backup_minutes"],
    }


def problems(found: dict[str, float | None], before: set[str]) -> set[str]:
    now = set()
    for name, limit in LIMITS.items():
        value, was_bad = found[name], name in before
        if was_bad if value is None else value > limit.most * (CLEARLY_BETTER if was_bad else 1):
            now.add(name)
    return now


def message(before: set[str], now: set[str]) -> str:
    lines = [f"PROBLEM: {x.wrong} What to do: {x.do}" for name, x in LIMITS.items() if name in now - before]
    return "\n".join(["OurTally", *lines, *(f"OK AGAIN: {name}." for name in LIMITS if name in before - now)])


def send(text: str) -> bool:
    """Never raises for a bad address or network. The address holds a secret, so it is never logged."""
    try:
        url = httpx.URL(os.environ.get("ALERT_WEBHOOK", ""))
        if url.scheme != "https" or not url.host:
            log.error("alert not sent: ALERT_WEBHOOK must be an https address")
            return False
        found = [str(a[4][0]) for a in socket.getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM)]
        if not all(ip_address(ip).is_global for ip in found):
            log.error("alert not sent: ALERT_WEBHOOK is not a public address")
            return False
        # Connect to the address we just checked: asking for it again could give another one.
        reply = client.post(url.copy_with(host=found[0]), json={"text": text}, headers={"Host": url.netloc.decode()},
                            extensions={"sni_hostname": url.host})
    except (OSError, ValueError, httpx.HTTPError, httpx.InvalidURL) as e:
        log.error("alert not sent: %s", type(e).__name__)
        return False
    if not reply.is_success:
        log.error("alert not sent: the webhook answered %s", reply.status_code)
    return reply.is_success


def check() -> None:
    with open(os.environ.get("WATCH_STATE", "/state/watch.json"), "a+") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # another copy is doing this round
        file.seek(0)
        try:
            before = set(json.load(file)) & set(LIMITS)
        except ValueError:  # new, or cut short by a crash
            before = set()
        now = problems(measure(health.status()), before)
        if now == before:
            return
        text = message(before, now)
        log.warning(text)
        if send(text):
            file.truncate(0)
            json.dump(sorted(now), file)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs whole addresses, and ours holds a secret
    signal.alarm(55)  # a round that hangs is stopped before the next one
    try:
        check()
    finally:
        pool.close()


if __name__ == "__main__":
    main()
