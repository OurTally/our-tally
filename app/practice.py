"""Practice questions: 1 to 5 numbers we can prove (app/known.py), hidden among a new volunteer's real questions.

How many is different for each person, and so are the places, so nobody can tell which they are. Someone who gets one wrong
gets the most, `new_helper_known_items`, and may have one in five wrong. After that every question is a real one. What
they answered before they passed counts from then on, see `count_earlier`."""
import hashlib
import random

from app import tasks
from app.db import Conn, Row, tx

CHANCE = 1 / 3  # that the next question is a practice question, while some are left


def needed(c: Conn, helper: Row, wrong: int) -> int:
    most = int(tasks.setting(c, "new_helper_known_items"))
    return most if wrong else 1 + int(hashlib.sha256(helper["id"].encode()).hexdigest(), 16) % most


def passes(c: Conn, helper: Row, right: int, wrong: int) -> bool:
    return right + wrong >= needed(c, helper, wrong) and wrong * 5 <= right + wrong


def left(c: Conn, helper: Row) -> bool:
    return bool(helper["known_right"] + helper["known_wrong"] < needed(c, helper, helper["known_wrong"]))


def due(c: Conn, helper: Row, real: bool) -> bool:
    """Is the next question for practice? `real`: a real one is free. When none is, practice is only worth their time if it
    makes answers count that they gave already."""
    if not left(c, helper):
        return False
    return random.random() < CHANCE if real else c.execute(
        """SELECT 1 FROM claims k JOIN tasks t ON t.id = k.task_id WHERE k.helper_id = %s AND k.state = 'answered' AND NOT k.counts
           AND t.reason <> 'known' AND t.state = 'open' LIMIT 1""", (helper["id"],)).fetchone() is not None


def count_earlier(helper_id: str, cookies: list[str]) -> None:
    """Once a volunteer has passed, count what they answered before. One at a time, so no two forms are locked together."""
    with tx() as c:
        waiting = c.execute(
            """SELECT k.id, k.task_id FROM claims k JOIN tasks t ON t.id = k.task_id JOIN helpers h ON h.id = k.helper_id
               WHERE h.id = %s AND h.trusted AND NOT h.suspended AND k.state = 'answered' AND NOT k.counts AND k.session_id IS NOT NULL
               AND k.answered_at >= coalesce(h.reset_at, '-infinity') AND t.state = 'open' AND t.reason <> 'known'
               ORDER BY k.answered_at""", (helper_id,)).fetchall()
    for k in waiting:
        with tx() as c:
            helper = tasks.lock_helper(c, helper_id)
            task, current = tasks.lock_task(c, k["task_id"])
            if not current or task["state"] != "open" or not tasks.trusted(helper) or tasks.reported(c, task["version_id"], cookies):
                continue
            if c.execute("UPDATE claims SET counts = true WHERE id = %s AND NOT counts AND state = 'answered' RETURNING 1", (k["id"],)).fetchone():
                tasks.decide(c, task, k["id"])
