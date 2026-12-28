"""Handing out tasks to volunteers, at random. app/tasks.py takes the answers and decides when enough people agree.
Questions about the station code never come here: volunteers do not know the codes, so db/schema/4_people.sql sends those tasks
straight to a reviewer."""
import random

import psycopg

from app import settle, tasks
from app.db import Conn, Row
from app.tasks import label, lock_helper, same, setting, trusted

LEASE_MINUTES = {"whole_form": 15}         # everything else: 3
QUESTIONS = {
    "number": "What number is written here?",
    "whole_form": "What is written in each box?",
    "detail": "What is written here?",
}

AI_LOOK_MINUTES = 10

# Open tasks this helper may take. `top` is the size of the largest group of people who agree. A task has as many live
# claims by trusted helpers as answers it still needs, and at most one by a helper who is not trusted.
# Only `tasks` is in the outer FROM, and OFFSET 0 keeps the rest a check on one task at a time: then the index on priority
# finds the first free task at once, instead of joining every form first.
FREE = f"""FROM tasks t WHERE t.state = 'open' AND t.reason <> 'known' AND EXISTS (
  SELECT 1 FROM form_versions v LEFT JOIN forms f ON f.id = v.form_id
  LEFT JOIN LATERAL (SELECT count(*) AS size FROM counted_answers k WHERE k.task_id = t.id
    GROUP BY {same('k.answer')} ORDER BY 1 DESC LIMIT 1) top ON true
  WHERE v.id = t.version_id AND (v.form_id IS NULL OR f.current_version_id = v.id)
  AND v.votes_status NOT IN ('received', 'preprocessed', 'escalated')  -- a report must not let people settle what no AI has read
  AND (t.ai_look IS DISTINCT FROM 'waiting' OR NOT EXISTS (SELECT 1 FROM reports r WHERE r.task_id = t.id
       HAVING min(r.at) > now() - interval '{AI_LOOK_MINUTES} minutes'))
  AND NOT EXISTS (SELECT 1 FROM tasks o JOIN claims x ON x.task_id = o.id AND x.helper_id = %(helper)s   -- seen, also under an older task
    WHERE o.version_id = t.version_id AND o.field IS NOT DISTINCT FROM t.field AND NOT (%(again)s AND x.state IN ('skipped', 'expired')))
  AND NOT EXISTS (SELECT 1 FROM claims x JOIN helper_sessions s ON s.id = x.session_id   -- another answer from here adds nothing
    WHERE x.task_id = t.id AND (coalesce(x.network_sha, s.network_sha) = %(network)s
      OR (s.wide_sha, s.agent_sha) = (%(wide)s, %(agent)s))
    AND (x.counts OR x.state = 'active' AND x.expires_at > clock_timestamp()))
  AND NOT EXISTS (SELECT 1 FROM reports r WHERE r.version_id = t.version_id AND r.reporter_sha = ANY(%(cookies)s))
  AND (SELECT count(*) FROM claims x JOIN helpers h ON h.id = x.helper_id WHERE x.task_id = t.id AND x.state = 'active'
       AND x.expires_at > clock_timestamp()
       AND (h.trusted AND NOT h.suspended AND h.known_right + h.known_wrong >= %(known_needed)s) = %(trusted)s)
    < CASE WHEN %(trusted)s THEN greatest(t.answers_needed - coalesce(top.size, 0), 1) ELSE 1 END OFFSET 0)"""


# Handing out tasks ------------------------------------------------------------------------------------------

def is_showing(c: Conn, helper_id: str, claim_id: str) -> bool:
    return c.execute("SELECT 1 FROM claims WHERE id = %s AND helper_id = %s AND state = 'active'", (claim_id, helper_id)).fetchone() is not None


def next_task(c: Conn, helper_id: str, session_id: str, cookies: list[str], leave: str | None = None) -> Row | None:
    """The helper's active claim, or a new one on a random task. None when there is nothing to do.
    `leave` is a claim to give back first. Sending the same request again gives the same new claim, because the old one is over.
    `cookies` are the hashes this browser may have sent reports with: nobody checks a form they reported."""
    helper = lock_helper(c, helper_id)
    if leave:
        c.execute("UPDATE claims SET state = 'skipped' WHERE id = %s AND helper_id = %s AND state = 'active'", (leave, helper_id))
    active = c.execute(
        "SELECT id, expires_at > clock_timestamp() AS live FROM claims WHERE helper_id = %s AND state = 'active'",
        (helper_id,),
    ).fetchone()
    if active and active["live"]:
        return show(c, active["id"])
    c.execute("UPDATE claims SET state = 'expired' WHERE helper_id = %s AND state = 'active'", (helper_id,))
    known_needed = setting(c, "new_helper_known_items")
    visit = c.execute("SELECT network_sha, wide_sha, agent_sha FROM helper_sessions WHERE id = %s", (session_id,)).fetchone()
    assert visit
    who = {"helper": helper_id, "network": visit["network_sha"], "wide": visit["wide_sha"], "agent": visit["agent_sha"],
           "cookies": cookies, "last": last_form(c, helper_id), "trusted": trusted(c, helper), "known_needed": known_needed}
    done = helper["known_right"] + helper["known_wrong"]
    still_learning = done < known_needed or (not helper["trusted"] and done < tasks.KNOWN_WINDOW)
    task = find(c, who)
    if still_learning or (task and random.random() < tasks.KNOWN_SHARE):
        known = c.execute(
            """SELECT t.id, t.kind FROM tasks t LEFT JOIN claims x ON x.task_id = t.id AND x.helper_id = %(helper)s
               WHERE t.reason = 'known' AND t.state = 'open' AND (x.id IS NULL OR %(learning)s AND x.state IN ('skipped', 'expired'))
               AND NOT EXISTS (SELECT 1 FROM staff p WHERE p.seen_as && %(mine)s::text[] AND (  -- nobody is tested on their own decision
                 EXISTS (SELECT 1 FROM review_cases d JOIN tasks o ON o.id = d.task_id WHERE d.staff_id = p.id
                   AND d.decision IS NOT NULL AND o.version_id = t.version_id AND o.field IN (t.field, 'whole_form'))
                 OR EXISTS (SELECT 1 FROM checked_numbers k WHERE (k.version_id, k.field) = (t.version_id, t.field)
                   AND p.id IN (k.checked_by, k.also_checked_by))))
               ORDER BY x.id IS NOT NULL, random() LIMIT 1""",  # one they left comes back like any other, when no new one is left
            {"helper": helper_id, "learning": still_learning, "mine": [helper_id, *cookies]},
        ).fetchone()
        if known:
            return claim(c, known, helper_id, session_id)
    for _ in range(10):
        if not task:
            return None
        with c.transaction() as attempt:
            c.execute("SELECT 1 FROM tasks WHERE id = %s FOR UPDATE", (task["id"],))
            # Look again while holding the lock: someone else may just have taken the last place.
            if c.execute(f"SELECT 1 {FREE} AND t.id = %(task)s", {**who, "task": task["id"]}).fetchone():
                return claim(c, task, helper_id, session_id)
            raise psycopg.Rollback(attempt)  # gives the lock back
        task = find(c, who)
    return None


def find(c: Conn, who: Row) -> Row | None:
    """A random free task that this helper has not seen, from the top priority that has one. Not from the form they had last,
    unless nothing else is free. Only when they have seen everything: one they saw and did not answer."""
    for again in (False, True):
        who["again"] = again  # also for the second look, under the lock
        top = c.execute(f"SELECT t.priority {FREE} ORDER BY t.priority, t.shuffle LIMIT 1", who).fetchone()
        if not top:
            continue
        for last, start in ((who["last"], random.random()), (who["last"], 0.0), (None, 0.0)):
            row = c.execute(
                f"""SELECT t.id, t.kind {FREE} AND t.priority = %(priority)s AND t.shuffle >= %(start)s
                    AND t.version_id IS DISTINCT FROM %(last)s ORDER BY t.shuffle LIMIT 1""",
                {**who, "priority": top["priority"], "start": start, "last": last},
            ).fetchone()
            if row:
                return row
    return None


def answered_nearby(c: Conn, helper_id: str, session_id: str) -> bool:
    """There are open numbers, but someone else on this network has already answered one: each network counts once."""
    return c.execute(
        """SELECT 1 FROM helper_sessions me JOIN helper_sessions s ON s.network_sha = me.network_sha AND s.helper_id <> me.helper_id
           JOIN claims k ON k.session_id = s.id AND (k.counts OR k.state = 'active' AND k.expires_at > clock_timestamp())
           JOIN tasks t ON t.id = k.task_id AND t.state = 'open' AND t.reason <> 'known'
           WHERE me.id = %s AND me.helper_id = %s LIMIT 1""", (session_id, helper_id)).fetchone() is not None


def last_form(c: Conn, helper_id: str) -> str | None:
    row = c.execute("""SELECT t.version_id FROM claims x JOIN tasks t ON t.id = x.task_id WHERE x.helper_id = %s
                       ORDER BY x.expires_at DESC LIMIT 1""", (helper_id,)).fetchone()
    return row["version_id"] if row else None


def claim(c: Conn, task: Row, helper_id: str, session_id: str) -> Row:
    row = c.execute(
        """INSERT INTO claims (task_id, helper_id, session_id, expires_at)
           VALUES (%s, %s, %s, clock_timestamp() + make_interval(mins => %s))
           ON CONFLICT (task_id, helper_id) DO UPDATE SET state = 'active', session_id = excluded.session_id,   -- seen before, not answered
             expires_at = excluded.expires_at, image_token = excluded.image_token, created_at = excluded.created_at
             WHERE claims.state IN ('skipped', 'expired') RETURNING id""",
        (task["id"], helper_id, session_id, LEASE_MINUTES.get(task["kind"], 3)),
    ).fetchone()
    assert row
    return show(c, row["id"])


def show(c: Conn, claim_id: str) -> Row:
    """Everything a helper is told about a task. Never the reason, X, other answers, what the AI or the ink
    check saw, or a known item."""
    row = c.execute(
        """SELECT c.id, c.image_token, c.expires_at, t.kind, t.field, t.version_id, e.name AS election, e.held_on::text
           FROM claims c JOIN tasks t ON t.id = c.task_id JOIN form_versions v ON v.id = t.version_id LEFT JOIN forms f ON f.id = v.form_id
           LEFT JOIN elections e ON e.id = f.election_id WHERE c.id = %s""",
        (claim_id,),
    ).fetchone()
    assert row
    whole = row["kind"] == "whole_form"
    key = f"?token={row['image_token']}"
    reply = {
        "claim_id": row["id"], "kind": row["kind"], "question": QUESTIONS[row["kind"]],
        "row_label": label(row["field"], {}) if row["kind"] == "detail" else None,  # a name could sway the reader
        "close_up_url": None if whole else f"/claims/{row['id']}/image{key}",
        "whole_row_url": None if whole else f"/claims/{row['id']}/row{key}",
        "whole_form_url": f"/claims/{row['id']}/form{key}", "expires_at": row["expires_at"],
        "election": {"name": row["election"], "held_on": row["held_on"]} if row["election"] else None,
    }
    if whole:
        reply["fields"] = [{"field": f, "label": label(f, {}).replace("Candidate", "Row")} for f in settle.vote_fields(c, row["version_id"])]
    return reply
