"""Volunteers saying that a task itself is wrong, instead of guessing an answer."""
from typing import Literal

from app import settle
from app.db import Conn, Row
from app.tasks import close, lock_task, my_task, reported, setting, to_reviewer, trusted

Wrong = Literal["wrong_row", "bad_close_up", "wrong_station", "wrong_form", "bad_photo"]


def flag(c: Conn, helper: Row, claim_id: str, problem: Wrong, session_id: str, network: str, cookies: list[str]) -> None:
    """Say that something is wrong instead of guessing. The place goes to someone else. Only enough trusted people on
    different networks change anything, and then only who looks next: a flag never touches the votes."""
    found = my_task(c, helper["id"], claim_id)
    known = found["reason"] == "known"
    task, current = (found, True) if known else lock_task(c, found["id"])
    counts = (not known and current and task["state"] == "open" and trusted(c, helper)
              and not reported(c, task["version_id"], cookies))
    saved = c.execute(
        """UPDATE claims SET state = 'flagged', problem = %s, counts = %s, session_id = %s, network_sha = %s,
             answered_at = clock_timestamp() WHERE id = %s AND state = 'active' AND expires_at > clock_timestamp()""",
        (problem, counts, session_id, network, claim_id),
    ).rowcount
    if saved and counts:
        act_on_flags(c, task)


def act_on_flags(c: Conn, task: Row) -> None:
    flags = c.execute(
        """SELECT count(DISTINCT k.network_sha) AS size, bool_and(k.problem IN ('wrong_row', 'bad_close_up')) AS close_up
            FROM claims k WHERE k.task_id = %s AND k.counts AND k.state = 'flagged'""",
        (task["id"],),
    ).fetchone()
    assert flags
    if flags["size"] < setting(c, "flags_needed"):
        return
    if task["kind"] == "number" and flags["close_up"]:
        # The close-up is no good, so people read the whole form instead. Reports follow to the new task.
        whole = settle.open_task(c, task["version_id"], "whole_form", "whole_form", task["reason"])
        if whole:
            close(c, task, "cancelled", None, task["answers_needed"])
            c.execute("UPDATE reports SET task_id = %s WHERE task_id = %s", (whole, task["id"]))
            return
    to_reviewer(c, task, task["answers_needed"])
