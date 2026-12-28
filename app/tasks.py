"""People checking numbers: taking answers, and deciding when enough people agree. app/handout.py hands out the tasks.

How an answer comes to count
- A new helper first gets known items. Answers count only once the helper is trusted: at least
  `new_helper_known_items` known items answered, and 90% of the last 20 right. Someone who gets one wrong keeps
  getting known items, up to 20, instead of doing work that does not count.
- With no known items in the database, helpers get real tasks, but nobody can become trusted, so nothing they
  type counts. Known items must be loaded before the crowd can settle anything.
- A task closes when X (`answers_needed`) trusted people, each on a different network, give the same value and mark.
  A network has one place on a task, its first answer, however many cookies and browsers it shows us. The same browser
  on a nearby network has one place too. After that the task goes to people elsewhere.
- Each person who goes against the largest group raises X by one. When X can no longer be reached within
  `max_answers` people, a reviewer decides. The same when nobody who is here can add an answer (`stuck`), or
  when people agree on something no AI reading saw (app.settle).
- A task from a mark waits up to 10 minutes for the AI to look again first.
- Nobody's answer or flag counts on a form they marked as wrong themselves.
- Helpers who are not trusted get at most one place on a task, beside the places for trusted people, so many new
  cookies cannot lock a task. A suspended helper is treated the same way and is never told.

Locks are always taken in this order: helper, form, form version, task, claim.
"""
from typing import Any, NoReturn

from psycopg.types.json import Jsonb

from app import settle
from app.answers import Answer, Mark, Typed, candidate_names, label, read_answer, typed_value
from app.db import Conn, Row, audit
from app.errors import Problem

__all__ = ["Answer", "Mark", "Typed", "candidate_names", "label", "read_answer", "typed_value"]  # used from here by the routes

KNOWN_SHARE = 0.1
KNOWN_WINDOW = 20
TRUST_LEVEL = 0.9


def fail(status: int, code: str, message: str) -> NoReturn:
    raise Problem(status, code, message)


def setting(c: Conn, key: str) -> Any:
    row = c.execute("SELECT value FROM settings WHERE key = %s", (key,)).fetchone()
    assert row, key
    return row["value"]


def same(column: str) -> str:
    """SQL for what makes two answers the same: the mark and value of every field. `045` and `45` are the same, and so are
    an empty box and a dash. The database has its own copy: `same_answer`."""
    return f"""(SELECT string_agg(concat_ws('=', e.key, replace(e.value->>'mark', 'dash_only', 'blank'), coalesce(e.value->>'value',
      CASE WHEN e.value->>'mark' = 'written' THEN upper(e.value->>'as_written') END)), '|' ORDER BY e.key)
      FROM jsonb_each({column}) e)"""


def trusted(c: Conn, helper: Row) -> bool:
    """Do this helper's answers count now? The number of known items needed can go up after they passed."""
    enough = helper["known_right"] + helper["known_wrong"] >= setting(c, "new_helper_known_items")
    return enough and helper["trusted"] and not helper["suspended"]


def reported(c: Conn, version_id: str, cookies: list[str]) -> bool:
    """Did this browser mark this form as wrong? Ask while holding the version's lock: saving a report takes it too."""
    return c.execute("SELECT 1 FROM reports WHERE version_id = %s AND reporter_sha = ANY(%s) LIMIT 1",
                     (version_id, cookies)).fetchone() is not None


def lock_helper(c: Conn, helper_id: str) -> Row:
    helper = c.execute("SELECT * FROM helpers WHERE id = %s FOR UPDATE", (helper_id,)).fetchone()
    if not helper:
        fail(401, "not_started", "Start helping first.")
    return helper


def skip(c: Conn, helper_id: str, claim_id: str) -> None:
    lock_helper(c, helper_id)
    my_task(c, helper_id, claim_id)
    c.execute("UPDATE claims SET state = 'skipped' WHERE id = %s AND state = 'active'", (claim_id,))


# Answers ----------------------------------------------------------------------------------------------------

def my_task(c: Conn, helper_id: str, claim_id: str) -> Row:
    task = c.execute(
        "SELECT t.* FROM claims c JOIN tasks t ON t.id = c.task_id WHERE c.id = %s AND c.helper_id = %s", (claim_id, helper_id)
    ).fetchone()
    if not task:
        fail(404, "not_found", "No such task.")
    return task


def lock_task(c: Conn, task_id: str) -> tuple[Row, bool]:
    """Lock the form, version and task, in that order. Returns the task, and whether its version is still current."""
    seen = c.execute("SELECT version_id FROM tasks WHERE id = %s", (task_id,)).fetchone()
    current = seen is not None and settle.lock_version(c, seen["version_id"]) is not None
    task = c.execute("SELECT * FROM tasks WHERE id = %s FOR UPDATE", (task_id,)).fetchone()
    assert task
    return task, current


def take_answer(c: Conn, helper: Row, claim_id: str, body: Answer, session_id: str, network: str,
                cookies: list[str]) -> str | None:
    """Save an answer and settle the task if it is the last one needed. Returns an error code, or None."""
    found = my_task(c, helper["id"], claim_id)
    answer = read_answer(c, found, body)
    known = found["reason"] == "known"
    task, current = (found, True) if known else lock_task(c, found["id"])
    mine = c.execute(
        "SELECT state, answer, expires_at > clock_timestamp() AS live FROM claims WHERE id = %s FOR UPDATE", (claim_id,)
    ).fetchone()
    assert mine
    if mine["state"] == "answered":  # a phone on a bad connection may send the same answer twice
        return None if mine["answer"] == answer else "already_answered"
    if mine["state"] in ("skipped", "flagged", "expired") or (mine["state"] == "active" and not mine["live"]):
        return "claim_expired"
    in_time = mine["state"] == "active" and current and task["state"] == "open"
    counts = in_time and not known and trusted(c, helper) and not reported(c, task["version_id"], cookies)
    c.execute(
        """UPDATE claims SET state = %s, answer = %s, counts = %s, session_id = %s, network_sha = %s,
             answered_at = clock_timestamp() WHERE id = %s""",
        ("answered" if in_time else "not_needed", Jsonb(answer), counts, session_id, network, claim_id),
    )
    if not in_time:  # kept as history, changes nothing
        return "form_replaced" if not current or task["state"] == "cancelled" else None
    if known:
        grade(c, helper)
    elif counts:
        decide(c, task, claim_id)
    return None


def grade(c: Conn, helper: Row) -> None:
    """Work out again whether this helper is trusted, after a known item."""
    last = [r["is_right"] for r in c.execute(
        f"""SELECT {same('c.answer')} = {same('t.known_answer')} AS is_right FROM claims c JOIN tasks t ON t.id = c.task_id
            JOIN helpers h ON h.id = c.helper_id
            WHERE h.id = %s AND t.reason = 'known' AND c.state = 'answered' AND c.answered_at >= coalesce(h.reset_at, '-infinity')
            ORDER BY c.answered_at DESC LIMIT {KNOWN_WINDOW}""",
        (helper["id"],),
    )]
    passes = len(last) >= setting(c, "new_helper_known_items") and sum(last) >= TRUST_LEVEL * len(last)
    c.execute(
        """UPDATE helpers SET known_right = known_right + %s, known_wrong = known_wrong + %s, trusted = %s WHERE id = %s""",
        (int(last[0]), int(not last[0]), passes, helper["id"]),
    )
    if helper["trusted"] and not passes:
        discount(c, helper["id"])
        c.execute("UPDATE helpers SET recheck_due = true WHERE id = %s", (helper["id"],))  # see app/suspend.py


def discount(c: Conn, helper_id: str) -> int:
    """Stop counting a helper's answers on tasks that are still open. X stays where it is."""
    return _stop_counting(c, "SELECT id FROM claims WHERE helper_id = %s AND counts", helper_id)


def discount_old_visits(c: Conn, keep: str) -> int:
    """The same for answers whose visit is about to be deleted: without it we cannot tell people apart."""
    return _stop_counting(c, """SELECT k.id FROM claims k JOIN helper_sessions s ON s.id = k.session_id
      WHERE k.counts AND s.last_seen_at < now() - %s::interval""", keep)


def _stop_counting(c: Conn, claims: str, value: str) -> int:
    tasks = f"SELECT task_id FROM claims WHERE id IN ({claims})"
    c.execute(f"SELECT 1 FROM tasks WHERE state = 'open' AND id IN ({tasks}) ORDER BY id FOR UPDATE", (value,))
    return c.execute(
        f"""UPDATE claims SET counts = false WHERE id IN ({claims})
            AND task_id IN (SELECT id FROM tasks WHERE state = 'open' AND id IN ({tasks}))""", (value, value)).rowcount


def decide(c: Conn, task: Row, claim_id: str) -> None:
    """After a counted answer, with the task locked: agreed, ask more people, or pass to a reviewer."""
    groups = c.execute(
        f"""SELECT count(*) AS size, bool_or(k.id = %s) AS has_new,
              (array_agg(k.answer ORDER BY k.id))[1] AS answer
            FROM counted_answers k WHERE k.task_id = %s GROUP BY {same('k.answer')} ORDER BY size DESC""",
        (claim_id, task["id"]),
    ).fetchall()
    mine = next((g for g in groups if g["has_new"]), None)
    if not mine:
        return  # someone on this network, or with this browser nearby, answered first
    largest_other = max((g["size"] for g in groups if g is not mine), default=0)
    against = mine["size"] - 1 < largest_other  # it did not join the largest group
    needed = task["answers_needed"] + int(against)
    top, total, most = groups[0], sum(g["size"] for g in groups), task["max_answers"]
    agreed = top["size"] >= needed
    if against and needed <= most:
        c.execute("UPDATE tasks SET answers_needed = %s WHERE id = %s", (needed, task["id"]))
    if agreed:
        if not settle.settle_task(c, task["id"], top["answer"], "people", "Volunteers gave the same answer"):
            to_reviewer(c, task, needed)
    elif total >= most or top["size"] + most - total < needed:
        to_reviewer(c, task, min(needed, most))


# Tasks without a new counted answer for 6 hours, though trusted people were here: every one of them, or someone on their
# network, already had a turn. A task that others could still take is only waiting in a long queue, so it stays, and so does one
# that somebody is working on now.
STUCK = """WITH here AS (SELECT DISTINCT s.helper_id, s.network_sha, s.wide_sha, s.agent_sha FROM helper_sessions s JOIN helpers h ON h.id = s.helper_id
    WHERE s.last_seen_at > now() - interval '6 hours' AND h.trusted AND NOT h.suspended
    AND h.known_right + h.known_wrong >= %(known_needed)s)
  SELECT t.id FROM tasks t JOIN form_versions v ON v.id = t.version_id LEFT JOIN forms f ON f.id = v.form_id
  WHERE t.state = 'open' AND t.reason <> 'known' AND (v.form_id IS NULL OR f.current_version_id = v.id)
  AND t.created_at < now() - interval '6 hours' AND (%(task)s::text IS NULL OR t.id = %(task)s)
  AND NOT EXISTS (SELECT 1 FROM claims k WHERE k.task_id = t.id AND k.counts AND k.answered_at > now() - interval '6 hours')
  AND EXISTS (SELECT 1 FROM here) AND NOT EXISTS (SELECT 1 FROM here WHERE NOT EXISTS (
    SELECT 1 FROM claims k LEFT JOIN helper_sessions s ON s.id = k.session_id
    WHERE k.task_id = t.id AND NOT (k.state = 'active' AND k.expires_at > now()) AND (k.helper_id = here.helper_id
      OR k.counts AND (k.network_sha = here.network_sha OR (s.wide_sha, s.agent_sha) = (here.wide_sha, here.agent_sha)))))"""


def stuck(c: Conn, task_id: str | None = None) -> list[str]:
    who = {"known_needed": setting(c, "new_helper_known_items"), "task": task_id}
    return [r["id"] for r in c.execute(STUCK, who)]


def pass_on(c: Conn, task_id: str) -> None:
    """Give a stuck task to a reviewer, unless someone answered while we waited for the lock."""
    task, _ = lock_task(c, task_id)
    if stuck(c, task_id):
        to_reviewer(c, task, task["answers_needed"])


def to_reviewer(c: Conn, task: Row, needed: int) -> None:
    close(c, task, "reviewer", None, needed)
    audit(c, "system", "sent_to_reviewer", {"version_id": task["version_id"], "field": task["field"]})


def close(c: Conn, task: Row, state: str, result: Row | None, needed: int) -> None:
    """End the crowd's part of a task. Anyone still working on it is no longer needed."""
    c.execute(
        """UPDATE tasks SET state = %s, result = %s, answers_needed = %s,
             closed_at = CASE WHEN %s = 'reviewer' THEN NULL ELSE clock_timestamp() END WHERE id = %s""",
        (state, Jsonb(result) if result else None, needed, state, task["id"]),
    )
    c.execute("UPDATE claims SET state = 'not_needed' WHERE task_id = %s AND state = 'active'", (task["id"],))
