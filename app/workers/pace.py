"""How much work at once, and how fast, from .env. The counting is in db/schema/9_pace.sql, shared by all workers."""
import logging
import random
import time
from collections.abc import Iterable
from datetime import datetime
from email.utils import parsedate_to_datetime

from app.config import settings
from app.db import tx
from app.jobs import QUEUES, held
from app.workers.openrouter import FREE, TryAgain, Usage

LEAST_TOKENS = 50_000  # a lower limit could be less than one long question, and its form would never be read
log = logging.getLogger("ourtally.workers")


class NoRoom(TryAgain):
    """The provider has no room for us now. The job goes back to its place in the queue, and nothing is lost."""

    def __init__(self, model: str, seconds: float, usage: Usage | None = FREE) -> None:
        super().__init__(f"{model} has no room for {seconds:.0f} s", usage)
        self.seconds = seconds + random.uniform(0, 1)  # not all at the same moment


def take(step: str, version_id: str, model: str, tokens: float) -> datetime:
    """A place for one request. Returns when it was given."""
    aside, since = held.pop((step, version_id, model), (None, None))
    with tx() as c:
        row = c.execute("SELECT * FROM take_place(%s, %s::numeric, %s::numeric, %s)", (model, tokens, aside, since)).fetchone()
    assert row
    if row["wait"]:
        raise NoRoom(model, row["wait"])
    at: datetime = row["at"]
    return at


def seconds(header: str) -> float | None:
    """Retry-After is a number of seconds, or a date."""
    if header.isascii() and header.isdecimal():
        return float(header)
    try:
        return max(0.0, parsedate_to_datetime(header).timestamp() - time.time())
    except ValueError:
        return None


def slow_down(model: str, version_id: str, sent_at: datetime, error: TryAgain) -> None:
    """After a refusal: all workers slow down together. An error that only this form meets is left to the usual tries,
    unless the provider says that it is overloaded, or how long to wait."""
    wait = seconds(error.wait)
    with tx() as c:
        row = c.execute("SELECT slow_down(%s, %s, %s, %s, %s, %s) AS wait",
                        (model, version_id, sent_at, error.code in (429, 503) or wait is not None, wait, str(error))).fetchone()
    if row and row["wait"] is not None:
        log.warning("slowing down for %s: %s, wait %.0f s", model, error, row["wait"])
        raise NoRoom(model, row["wait"], error.usage) from error


# The settings --------------------------------------------------------------------------------------------------

def number(name: str, text: str, least: int = 0) -> int:
    text = text.strip() or "0"
    if not (text.isascii() and text.isdecimal()) or not least <= int(text) <= 2_000_000_000:
        rule = "a whole number, 1 or more" if least else "a whole number; 0 or empty means no limit"
        raise ValueError(f"{name.upper()} must be {rule}, not {text!r}")
    return int(text)


def for_models(name: str, text: str, models: Iterable[str], tested: Iterable[str]) -> dict[str, int]:
    """A number for every model, or `model=number` for some, with commas between. The rest have no limit."""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    named = {m.strip(): n for m, n in (p.rsplit("=", 1) for p in parts if "=" in p)}
    plain = [p for p in parts if "=" not in p]
    if unknown := sorted(set(named) - set(tested)):
        raise ValueError(f"{name.upper()} names a model that is not tested: {', '.join(unknown)}")
    if len(plain) > 1 or len(named) + len(plain) != len(parts):
        raise ValueError(f"{name.upper()} takes one number for all models, and each model once")
    rest = number(name, plain[0] if plain else "")
    each = {m: number(name, n) for m, n in named.items()}
    return {m: each.get(m, rest) for m in models}


def save(queues: list[str], first: list[str], second: list[str], tested: Iterable[str]) -> dict[str, int]:
    """Check the settings and make them count for all workers, from now on. Returns the jobs at once of each queue here."""
    jobs = {q: number(f"{q}_jobs", getattr(settings, f"{q}_jobs"), 1) for q in QUEUES}
    speed = {q: number(f"{q}_per_minute", getattr(settings, f"{q}_per_minute")) for q in QUEUES}
    models = [*first, *second]
    requests = for_models("ai_requests_per_minute", settings.ai_requests_per_minute, models, tested)
    tokens = for_models("ai_tokens_per_minute", settings.ai_tokens_per_minute, models, tested)
    if low := [t for t in tokens.values() if 0 < t < LEAST_TOKENS]:
        raise ValueError(f"AI_TOKENS_PER_MINUTE must be at least {LEAST_TOKENS}, or 0 for no limit, not {low[0]}")
    asks = {"preprocess": [], "first_pass": first, "second_pass": second[:1]}  # the others only when the first left a doubt
    rows: list[tuple[str, int, int, int | None, list[str]]] = [(q, speed[q], 0, jobs[q], asks[q]) for q in QUEUES if q in queues]
    if set(queues) - {"preprocess"}:
        rows += [(m, requests[m], tokens[m], None, []) for m in models]
    with tx() as c:
        for row in sorted(rows, key=lambda r: (r[0] not in QUEUES, r[0])):
            c.execute("""INSERT INTO paces (name, per_minute, tokens_per_minute, jobs, models) VALUES (%s, %s, %s, %s, %s)
                         ON CONFLICT (name) DO UPDATE SET per_minute = excluded.per_minute, jobs = excluded.jobs,
                           tokens_per_minute = excluded.tokens_per_minute, models = excluded.models""", row)
            log.info("%s: %s a minute over all workers%s%s", row[0], row[1] or "no limit", f", {row[2]} tokens a minute" if row[2] else "",
                     f", {row[3]} at once here" if row[3] else "")
    return {q: jobs[q] for q in queues}
