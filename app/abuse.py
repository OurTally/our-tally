"""Find sessions that look abusive, from signals that do not say who someone is: the cookie, the session, the network
and the browser, all stored as keyed hashes. This only points staff to a session. It never suspends anyone by itself,
because many honest phones share a network and a browser."""
from app.db import Conn, Row

SUSPECTS = """
WITH s AS (
  SELECT s.*, h.known_right, h.known_wrong, h.suspended FROM helper_sessions s JOIN helpers h ON h.id = s.helper_id
  WHERE s.last_seen_at > now() - %(since)s::interval),
work AS (
  SELECT session_id, count(*) FILTER (WHERE state = 'answered') AS answers, count(*) FILTER (WHERE state = 'skipped') AS skips,
    count(*) FILTER (WHERE state = 'flagged') AS flags, count(*) FILTER (WHERE state = 'expired') AS expired,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM answered_at - created_at))
      FILTER (WHERE state = 'answered') AS seconds_each
  FROM claims WHERE session_id IN (SELECT id FROM s) GROUP BY session_id),
wrong AS (       -- answers on real items that differ from what was finally decided
  SELECT cl.session_id, count(*) AS overruled FROM claims cl JOIN tasks t ON t.id = cl.task_id
  WHERE cl.session_id IN (SELECT id FROM s) AND cl.state = 'answered' AND t.reason <> 'known' AND t.state IN ('agreed', 'resolved') AND EXISTS (
    SELECT 1 FROM jsonb_each(cl.answer) a WHERE t.result ? a.key
      AND (replace(a.value->>'mark', 'dash_only', 'blank'), coalesce(a.value->>'value', upper(a.value->>'as_written')))   -- codes and text have no value
        IS DISTINCT FROM (replace(t.result->a.key->>'mark', 'dash_only', 'blank'), coalesce(t.result->a.key->>'value', upper(t.result->a.key->>'as_written'))))
  GROUP BY cl.session_id),
twins AS (       -- different cookies with the same network and browser
  SELECT network_sha, agent_sha, count(DISTINCT helper_id) AS cookies FROM s GROUP BY network_sha, agent_sha),
crowd AS (SELECT wide_sha, count(DISTINCT helper_id) AS cookies FROM s GROUP BY wide_sha)
SELECT s.id, s.helper_id, s.device, s.started_at, s.last_seen_at, s.suspended, s.known_right, s.known_wrong,
  left(s.network_sha, 10) AS network, left(s.agent_sha, 10) AS browser,
  coalesce(w.answers, 0) AS answers, coalesce(w.skips, 0) AS skips, coalesce(w.flags, 0) AS flags,
  round(w.seconds_each::numeric, 1)::float AS seconds_each, coalesce(x.overruled, 0) AS overruled,
  t.cookies AS same_network_and_browser, c.cookies AS nearby_networks,
  array_remove(ARRAY[
    CASE WHEN s.known_wrong >= 3 AND s.known_wrong * 10 > s.known_right + s.known_wrong THEN 'fails_known_items' END,
    CASE WHEN w.answers >= 10 AND w.seconds_each < 1.5 THEN 'too_fast_for_a_person' END,
    CASE WHEN x.overruled >= 3 AND x.overruled * 5 > w.answers THEN 'often_overruled' END,
    CASE WHEN w.skips + w.flags + w.expired >= 10 AND w.skips + w.flags + w.expired > 2 * w.answers THEN 'avoids_items' END,
    CASE WHEN t.cookies >= 5 THEN 'many_cookies_one_browser' END], NULL) AS signals
FROM s LEFT JOIN work w ON w.session_id = s.id LEFT JOIN wrong x ON x.session_id = s.id
JOIN twins t USING (network_sha, agent_sha) JOIN crowd c USING (wide_sha)
"""


def suspects(c: Conn, since: str = "1 day", limit: int = 100) -> list[Row]:
    """Sessions with at least one warning sign, worst first."""
    return c.execute(
        f"SELECT * FROM ({SUSPECTS}) q WHERE cardinality(signals) > 0 "
        "ORDER BY cardinality(signals) DESC, overruled DESC, answers DESC LIMIT %(limit)s",
        {"since": since, "limit": limit},
    ).fetchall()
