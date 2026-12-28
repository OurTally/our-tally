"""How fast the queues are emptied now, for staff and app/watch.py."""
from app.db import Conn, Row

FULL = 0.7  # at this share of a limit, the limit is why jobs wait: nothing is broken

# A limit of null means there is none. `limit_now` is lower than `limit` for a while after the provider refused requests.
PACE = """
  SELECT p.name, p.jobs AS jobs_per_worker, p.models, nullif(p.per_minute, 0) AS limit, nullif(p.tokens_per_minute, 0) AS tokens_limit,
    coalesce(sum(u.uses), 0)::int AS last_minute, coalesce(sum(u.tokens), 0)::int AS tokens_last_minute,
    CASE WHEN p.cap IS NOT NULL AND (p.per_minute = 0 AND p.cut_at > now() - interval '1 hour' OR pace_now(p, now()) < p.per_minute)
      THEN floor(greatest(1, pace_now(p, now())))::int END AS limit_now,
    CASE WHEN p.slow_until > now() THEN p.slow_until END AS slowed_down_until, p.why,
    greatest(p.cut_at, p.slow_until) < now() - interval '5 minutes' AS better
  FROM paces p LEFT JOIN pace_use u ON u.name = p.name AND u.second > now() - interval '61 s'
  GROUP BY p.name ORDER BY p.name"""


def full(p: Row) -> bool:
    """While the provider still refuses, waiting jobs are not only waiting for their turn: that may become an alarm."""
    limit = p["limit_now"] if p["better"] and p["limit_now"] else p["limit"]
    return bool(limit and p["last_minute"] >= FULL * limit or p["tokens_limit"] and p["tokens_last_minute"] >= FULL * p["tokens_limit"])


def add_pace(c: Conn, queues: list[Row]) -> list[Row]:
    """Add its speed to each queue, and return the speed of each AI model."""
    found = {p["name"]: p for p in c.execute(PACE)}
    for q in queues:
        p = found.pop(q["queue"], None)
        asked = [found[m] for m in p["models"] if m in found] if p else []
        q |= {
            "jobs_per_worker": p and p["jobs_per_worker"], "started_last_minute": p and p["last_minute"], "limit_a_minute": p and p["limit"],
            "at_its_limit": bool(p) and any(full(x) for x in [p, *asked] if x),
            "minutes_to_empty": -(-q["waiting"] // p["last_minute"]) if p and p["last_minute"] else None if q["waiting"] else 0,
        }
    return [{"model": p["name"], "requests_last_minute": p["last_minute"], "requests_limit": p["limit"], "tokens_last_minute": p["tokens_last_minute"],
             "tokens_limit": p["tokens_limit"], "slowed_to": p["limit_now"], "slowed_down_until": p["slowed_down_until"],
             "why": p["why"] if p["limit_now"] or p["slowed_down_until"] else None} for p in found.values()]
