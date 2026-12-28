"""Asking people to help: `python -m app.invitations`. Every 5 minutes it works out how many people the waiting work
needs, takes away those already helping, and invites that many at random. Too few came? The next round asks others.

A message says only how much there is to check. An invitation is saved before it is sent, so a crash can lose a message
but never send it twice.
"""
import logging
import math
import re
import socket
import time
from base64 import urlsafe_b64encode
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from ipaddress import ip_address
from zoneinfo import ZoneInfo

import psycopg
import requests
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from psycopg.types.json import Jsonb
from py_vapid import Vapid, VapidException
from pywebpush import WebPushException, webpush

from app.config import settings
from app.db import Conn, Row, pool, tx
from app.tasks import setting

log = logging.getLogger("invitations")
NAIROBI = ZoneInfo("Africa/Nairobi")
EVERY = 300            # seconds between rounds
VISIT = 5              # minutes we ask for
MINUTES = "CASE t.kind WHEN 'whole_form' THEN 5 ELSE 0.25 END"  # a guess at the time one answer takes
MOST = 2000            # people in one round
APART = "4 hours"      # between two messages to one phone
RESULTS_DAYS = 7       # election day and the week after it
SEND_FOR = 300         # seconds a round may keep sending
KEEP_FOR = 1440        # seconds the push service keeps a message for a phone that is off
BEFORE_QUIET = 1800    # so nothing is sent this close to quiet hours, or it could arrive during them

PUSH_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com", ".push.apple.com", ".notify.windows.com")

# Answers still missing on tasks for people, on forms that were not replaced.
WAITING = f"""SELECT count(*) AS tasks, coalesce(max(missing), 0) AS people, coalesce(sum(missing * minutes), 0) AS minutes
  FROM (SELECT {MINUTES} AS minutes, greatest(1, t.answers_needed - (SELECT count(*) FROM claims k
            WHERE k.task_id = t.id AND k.counts AND k.state = 'answered')) AS missing
          FROM tasks t JOIN form_versions v ON v.id = t.version_id LEFT JOIN forms f ON f.id = v.form_id
          WHERE t.state = 'open' AND t.reason <> 'known' AND (v.form_id IS NULL OR f.current_version_id = v.id)) w"""
HELPING = "SELECT helper_id FROM helper_sessions WHERE last_seen_at > %(now)s - interval '10 minutes'"


def seconds(start: str, end: str) -> str:
    """SQL: seconds from one time of day to the next time it is `end`."""
    return f"mod(extract(epoch FROM {end} - {start})::int + 86400, 86400)"


def quiet(start: str, end: str) -> str:
    """SQL: is it between these times, or about to be? The same time twice means no quiet hours."""
    clock = "%(clock)s::time"
    return f"""({start} <> {end} AND ({seconds(start, clock)} < {seconds(start, end)}
                OR {seconds(clock, start)} <= {BEFORE_QUIET}))"""


# Earlier messages are counted by phone, so a phone that started again with a new cookie gets no extra ones.
CHOOSE = f"""WITH sent AS (
    SELECT o.push->>'endpoint' AS phone, max(i.sent_at) AS last_at,
           count(*) FILTER (WHERE (i.sent_at AT TIME ZONE 'Africa/Nairobi')::date = %(day)s) AS today
    FROM invitations i JOIN helpers o ON o.id = i.helper_id GROUP BY 1),
  phones AS (
    SELECT DISTINCT ON (h.push->>'endpoint') h.id, h.push FROM helpers h LEFT JOIN sent ON sent.phone = h.push->>'endpoint'
    WHERE h.push IS NOT NULL AND NOT h.suspended AND h.id NOT IN ({HELPING})
      AND coalesce(sent.today, 0) < least(coalesce((h.quiet->>'per_day')::int, 2), %(per_day)s)
      AND (sent.last_at IS NULL OR sent.last_at <= %(now)s - interval '{APART}')
      AND (coalesce((h.quiet->>'nights')::boolean, false) OR NOT {quiet("time '22:00'", "time '07:00'")})
      AND NOT {quiet("coalesce(h.quiet->>'quiet_from', '22:00')::time", "coalesce(h.quiet->>'quiet_to', '07:00')::time")})
  SELECT id, push FROM phones ORDER BY random() LIMIT %(people)s"""


def choose(c: Conn, now: datetime) -> tuple[str, list[Row]]:
    """The message and the phones to send it to, already saved as invited."""
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended('invitations', 0))")
    recent = c.execute("SELECT 1 FROM invitations WHERE sent_at > %s - interval '4 minutes' LIMIT 1", (now,)).fetchone()
    if recent or not setting(c, "invitations_on"):  # recent: another copy of this process has just done this round
        return "", []
    c.execute("DELETE FROM invitations WHERE sent_at < %s - interval '2 days'", (now,))
    work = c.execute(WAITING).fetchone()
    helping = c.execute(f"SELECT count(*) AS n FROM helpers WHERE trusted AND NOT suspended AND id IN ({HELPING})",
                        {"now": now}).fetchone()
    assert work and helping
    people = max(work["people"], math.ceil(work["minutes"] / VISIT)) - helping["n"]
    if people <= 0:
        return "", []
    local = now.astimezone(NAIROBI)
    results = c.execute("SELECT 1 FROM elections WHERE status = 'open' AND %s - held_on BETWEEN 0 AND %s LIMIT 1",
                        (local.date(), RESULTS_DAYS)).fetchone()
    phones = c.execute(CHOOSE, {"now": now, "day": local.date(), "clock": local.time().replace(microsecond=0),
                                "per_day": 4 if results else 2, "people": min(people, MOST)}).fetchall()
    c.execute("INSERT INTO invitations (helper_id, sent_at) SELECT unnest(%s::text[]), %s", ([p["id"] for p in phones], now))
    return message(work["tasks"]), phones


def message(count: int) -> str:
    return f"{count:,} {'number needs' if count == 1 else 'numbers need'} checking. Can you help for {VISIT} minutes?"


# Sending ----------------------------------------------------------------------------------------------------

def push_host(endpoint: str) -> str | None:
    """The host, if this is a plain https address at a push service we know. The address came from a stranger, and
    programs disagree about odd ones such as https://a\\@b/, so anything unusual is refused."""
    found = re.fullmatch(r"https://([a-z0-9.-]+)(:443)?/[!-\[\]-~]*", endpoint)
    host = found[1] if found else ""
    return host if any(host == h or (h[0] == "." and host.endswith(h)) for h in PUSH_HOSTS) else None


def is_public(host: str) -> bool:
    return all(ip_address(a[4][0]).is_global for a in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))


def send(push: Row, text: str, key: Vapid) -> str:
    """Send one message. Returns `sent`, `failed`, or `gone` when this subscription can never work again."""
    host = push_host(push["endpoint"])
    if not host:
        return "gone"
    try:
        if not is_public(host):
            return "failed"
        with requests.Session() as web:
            web.trust_env = False   # no proxy or password file from the environment
            web.max_redirects = 0   # a redirect could lead anywhere
            webpush(push, text, key, {"sub": settings.site_url}, timeout=10, ttl=KEEP_FOR, requests_session=web)
    except WebPushException as e:
        return "gone" if e.response is None or e.response.status_code in (404, 410) else "failed"
    except OSError:                 # the network, including everything `requests` raises
        return "failed"
    except (ValueError, IndexError):  # the phone's keys are not real keys
        return "gone"
    return "sent"


def run_round(key: Vapid, now: datetime | None = None) -> Counter[str]:
    with tx() as c:
        text, phones = choose(c, now or datetime.now(UTC))
    stop = time.monotonic() + SEND_FOR

    def one(phone: Row) -> str:
        return send(phone["push"], text, key) if time.monotonic() < stop else "too_late"

    with ThreadPoolExecutor(20) as threads:
        results = list(threads.map(one, phones))
    gone = [Jsonb(p["push"]) for p, result in zip(phones, results, strict=True) if result == "gone"]
    if gone:
        with tx() as c:             # matched on the subscription itself: the phone may have sent a new one meanwhile
            c.execute("UPDATE helpers SET push = NULL, quiet = NULL WHERE push = ANY(%s)", (gone,))
    return Counter(results)


def public_key() -> str | None:
    """The public half of our key, as a browser wants it. None when invitations are not set up."""
    if not settings.vapid_private_key:
        return None
    point = Vapid.from_string(settings.vapid_private_key).public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return urlsafe_b64encode(point).rstrip(b"=").decode()


def load_key() -> Vapid:
    """The key that signs our messages. Signs once, so a bad key or address stops us now and not at the first message."""
    try:
        key = Vapid.from_string(settings.vapid_private_key)
        key.sign({"aud": "https://example.com", "sub": settings.site_url})
    except (ValueError, VapidException):
        raise SystemExit("Invitations need VAPID_PRIVATE_KEY, and a SITE_URL that starts with https://") from None  # the cause could show the key
    return key


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    key = load_key()
    try:
        while True:
            try:
                log.info("round: %s", dict(run_round(key)))
            except psycopg.Error as e:  # the database may be back by the next round
                log.error("round failed: %s", type(e).__name__)
            time.sleep(EVERY)
    finally:
        pool.close()


if __name__ == "__main__":
    main()
