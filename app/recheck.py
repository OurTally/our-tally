"""Does IEBC's site really have the files we were sent? A stolen scraper account could send a made-up form under a real
address. So now and then this fetches a few random recent files from their own address and compares the hashes.

It does nothing while the setting `recheck_sources_on` is off, which is how it starts. It asks only IEBC's site, follows
no redirect, sends one request at a time and waits two seconds before each. Anything that is not the file, such as a bot
check, ends the round: we never try to get past one. It runs in a reading queue, whose worker may use the internet.

No transaction is open during a download: a short one reserves the turn, and another saves the result if the turn is
still ours. A turn ends by itself after a while, so a worker that dies holds up nothing.

A difference is looked at again later. IEBC does replace files, so then:
- the site has our file after all: nothing was wrong
- it has a file that the scraper sent us after this one, or one that it says is newer than our upload, or a different file
  each time, or no answer: a question for an admin, listed in the overview
- otherwise it has served something else all along: uploads stop, the public log says so, and this job fails, which
  app/health.py counts and app/watch.py sends to us."""
import logging
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import NamedTuple
from uuid import uuid4

import httpx
from psycopg.types.json import Jsonb

from app import storage
from app.db import Conn, Row, audit, tx
from app.errors import Problem
from app.jobs import CHORE, queue
from app.routes.uploads import MAX_FILE, check_source, media_type
from app.tasks import setting

log = logging.getLogger("ourtally.recheck")
client = httpx.Client(timeout=20, trust_env=False, follow_redirects=False, headers={"Accept-Encoding": "identity"})
FILES = 3            # in one round
APART = 2.0          # seconds before each request
LONGEST = 60         # seconds for one file
AGAIN = 20           # minutes until a difference is looked at again
TURN = 150           # seconds until a turn ends by itself: more than LONGEST and the time limits of `client` together
TRIES = 5            # later looks that got no answer, before an admin is asked

# The newest upload for each address, from the last day, unless an admin was already told about that file.
SAMPLE = """SELECT id FROM (SELECT DISTINCT ON (source_url) id, version_id FROM sightings
    WHERE seen_at > now() - interval '1 day' ORDER BY source_url, seen_at DESC, id DESC) s
  WHERE NOT EXISTS (SELECT 1 FROM audit_log l WHERE l.detail->>'version_id' = s.version_id
    AND l.action IN ('source_question', 'source_mismatch')) ORDER BY random() LIMIT %s"""
LATER = """SELECT procrastinate_defer_jobs_v2(ARRAY[ROW('first_pass', 'look_again', 5, NULL, %(lock)s, %(args)s,
    now() + make_interval(mins => %(again)s), NULL)::procrastinate_job_to_defer_v2])
  WHERE NOT EXISTS (SELECT 1 FROM procrastinate_jobs WHERE queueing_lock = %(lock)s AND status = 'todo')"""


class NoAnswer(Exception):
    """The site did not give us a file. That says nothing about ours."""


class NoTurn(Exception):
    """Another worker is asking, or took over because we needed too long."""


class SourceMismatch(Exception):
    """Uploads were stopped."""


class Served(NamedTuple):
    sha256: str
    changed_at: datetime | None  # when the site says the file last changed


def take_turn() -> tuple[str, float]:
    """Only one worker asks at a time. Returns our turn, and how many seconds to wait before asking."""
    turn = uuid4().hex
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(7005)")
        if c.execute("SELECT 1 FROM rate_limits WHERE action = 'recheck turn' AND until > clock_timestamp()").fetchone():
            raise NoTurn
        start = c.execute("""SELECT greatest(clock_timestamp(), max(until)) AS at FROM rate_limits WHERE action = 'recheck pace'""").fetchone()
        assert start
        c.execute("""INSERT INTO rate_limits (action, who, until) VALUES ('recheck turn', %s, %s + make_interval(secs => %s)),
                       ('recheck pace', %s, %s + make_interval(secs => %s))""", (turn, start["at"], TURN, turn, start["at"], APART))
        wait = c.execute("SELECT extract(epoch FROM %s - clock_timestamp())::float AS s", (start["at"],)).fetchone()
        assert wait
    return turn, max(0.0, wait["s"])


def end_turn(c: Conn, turn: str) -> None:
    """Call it in the transaction that saves the result. Raises when the turn is no longer ours, so nothing is saved."""
    c.execute("SELECT pg_advisory_xact_lock(7005)")
    if not c.execute("DELETE FROM rate_limits WHERE action = 'recheck turn' AND who = %s AND until > clock_timestamp()", (turn,)).rowcount:
        raise NoTurn


def fetch(url: str) -> tuple[str, Served | NoAnswer]:
    check_source(url)
    turn, wait = take_turn()
    time.sleep(wait)
    try:
        return turn, _get(url)
    except NoAnswer as e:
        return turn, e
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        return turn, NoAnswer(type(e).__name__)


def _get(url: str) -> Served:
    data, stop = bytearray(), time.monotonic() + LONGEST
    with client.stream("GET", url) as reply:
        if reply.status_code != 200:
            raise NoAnswer(f"status {reply.status_code}")
        for part in reply.iter_bytes(65536):
            data += part
            if len(data) > MAX_FILE or time.monotonic() > stop:
                raise NoAnswer("too large or too slow")
        changed = reply.headers.get("last-modified", "")
    try:
        media_type(bytes(data))
    except Problem as e:
        raise NoAnswer("not a form file") from e
    try:
        at = parsedate_to_datetime(changed)
    except ValueError:
        at = None
    return Served(storage.sha256(bytes(data)), at.replace(tzinfo=at.tzinfo or UTC) if at else None)


def is_on() -> bool:
    with tx() as c:
        return setting(c, "recheck_sources_on") is True


def load(sighting_id: int) -> Row:
    with tx() as c:
        row = c.execute("""SELECT s.id, s.version_id, s.source_url, s.seen_at, v.sha256 FROM sightings s
                           JOIN form_versions v ON v.id = s.version_id WHERE s.id = %s""", (sighting_id,)).fetchone()
    assert row
    return row


@queue.periodic(cron="*/10 * * * *", periodic_id="recheck_sources")
@queue.task(name="recheck_sources", priority=CHORE, queue="first_pass", queueing_lock="recheck_sources")
def recheck_sources(timestamp: int) -> None:
    if not is_on():
        return
    with tx() as c:
        chosen = [r["id"] for r in c.execute(SAMPLE, (FILES,))]
    for sighting_id in chosen:
        s = load(sighting_id)
        try:
            turn, served = fetch(s["source_url"])
            with tx() as c:
                end_turn(c, turn)
                if isinstance(served, Served) and served.sha256 != s["sha256"]:
                    log.warning("the source has another file than %s: looking again in %s minutes", s["version_id"], AGAIN)
                    look_later(c, sighting_id, served.sha256, 1)
        except NoTurn:
            return
        if isinstance(served, NoAnswer):
            log.warning("no file from the source, so this round ends: %s", served)
            return


def look_later(c: Conn, sighting_id: int, first_sha: str, attempt: int) -> None:
    c.execute(LATER, {"lock": f"look_again:{sighting_id}", "again": AGAIN,
                      "args": Jsonb({"sighting_id": sighting_id, "first_sha": first_sha, "attempt": attempt})})


@queue.task(name="look_again", priority=CHORE, queue="first_pass")
def look_again(sighting_id: int, first_sha: str, attempt: int) -> None:
    if not is_on():
        return
    s = load(sighting_id)
    try:
        turn, served = fetch(s["source_url"])
        with tx() as c:
            end_turn(c, turn)
            stopped = decide(c, s, first_sha, attempt, served)
    except NoTurn:
        with tx() as c:
            look_later(c, sighting_id, first_sha, attempt)
        return
    if stopped:  # after the commit, so that the failed job undoes nothing
        raise SourceMismatch(f"uploads are stopped: IEBC's site does not have the file of {s['version_id']}")


def decide(c: Conn, s: Row, first_sha: str, attempt: int, served: Served | NoAnswer) -> bool:
    """The second look. True: uploads were stopped."""
    if isinstance(served, NoAnswer):
        if attempt < TRIES:
            look_later(c, s["id"], first_sha, attempt + 1)
        else:
            ask_admin(c, s, first_sha, f"The source had another file, and then gave no file {TRIES} times: {served}.")
        return False
    if served.sha256 == s["sha256"]:
        log.info("the source has %s after all", s["version_id"])
        return False
    if why := innocent(c, s, first_sha, served):
        ask_admin(c, s, served.sha256, why)
        return False
    stop_uploads(c, s, served.sha256)
    return True


def innocent(c: Conn, s: Row, first_sha: str, served: Served) -> str | None:
    """A sign that IEBC replaced the file. That it has a file we were sent *before* this one is no such sign: it is what a
    made-up replacement looks like."""
    if c.execute("""SELECT 1 FROM sightings x JOIN form_versions v ON v.id = x.version_id
                    WHERE v.sha256 = %s AND x.source_url = %s AND x.id > %s""", (served.sha256, s["source_url"], s["id"])).fetchone():
        return "The source now has a newer file, which we also have."
    if served.changed_at and served.changed_at > s["seen_at"]:
        return "The source has another file, changed after ours was uploaded."
    if served.sha256 != first_sha:
        return "The source had a different file each time."
    return None


def _detail(s: Row, sha: str) -> Row:
    return {"version_id": s["version_id"], "source_url": s["source_url"], "sha256": s["sha256"], "sha256_at_source": sha}


def ask_admin(c: Conn, s: Row, sha: str, why: str) -> None:
    audit(c, "system", "source_question", {**_detail(s, sha), "question": why})


def stop_uploads(c: Conn, s: Row, sha: str) -> None:
    was_on = c.execute("""UPDATE settings SET value = 'false', changed_at = now() WHERE key = 'uploads_on' AND value <> 'false'
                          RETURNING key""").fetchone()
    if was_on:
        audit(c, "system", "settings_changed", {"old": {"uploads_on": True}, "new": {"uploads_on": False},
                                                "reason": "A file we were sent is not on IEBC's site"})
    audit(c, "system", "source_mismatch", _detail(s, sha))
