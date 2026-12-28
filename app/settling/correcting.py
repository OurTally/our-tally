"""When a reviewer's decision is corrected: taking back the questions that only the earlier decision caused."""
from psycopg.types.json import Jsonb

from app import checks, tasks
from app.checks import Value
from app.db import Conn, Row, audit
from app.settling.base import REGISTERED, doubtful, public, saved_rows


def withdraw_questions(c: Conn, v: Row, task: Row, fields: list[str]) -> None:
    """A wrong decision can break the sum, and then the numbers AI read are asked again. Once `task` has corrected it and
    everything adds up, those questions have no reason any more. One stays if a mark joined it, or if anyone typed another
    number, flagged it or decided on it: that is new evidence. They were opened in the same transaction as the earlier decision, so at
    exactly the time it was closed."""
    rows = saved_rows(c, "field_results", v["id"]) | saved_rows(c, "proposed_results", v["id"])
    if any(f not in rows for f in fields if f != REGISTERED):
        return
    read: dict[str, Value] = {f: rows[f]["read"] for f in fields if f in rows}
    if "sums_differ" in checks.faults(read, v["register"]):
        return
    doubts = doubtful(v, fields, read, [f for f, x in read.items() if x.mark != "written"])
    for f, ours in read.items():
        if f in doubts or f == task["field"] or rows[f]["settled_by"] != "ai":
            continue
        gone = c.execute(
            f"""UPDATE tasks t SET state = 'cancelled', closed_at = now() WHERE version_id = %(v)s AND field = %(f)s
                  AND state IN ('open', 'reviewer') AND kind = 'number' AND reason = 'doubt' AND NOT disputed
                  AND created_at IN (SELECT closed_at FROM tasks WHERE version_id = %(v)s AND state = 'resolved'
                    AND id <> %(task)s AND field IN (%(corrected)s, 'whole_form'))
                  AND NOT EXISTS (SELECT 1 FROM claims k WHERE k.task_id = t.id AND (k.state = 'flagged'
                    OR (k.answer IS NOT NULL AND {tasks.same('k.answer')} IS DISTINCT FROM {tasks.same('%(ours)s::jsonb')})))
                  AND NOT EXISTS (SELECT 1 FROM review_cases r WHERE r.task_id = t.id AND r.decision IS NOT NULL)
                RETURNING id""",
            {"v": v["id"], "f": f, "task": task["id"], "corrected": task["field"], "ours": Jsonb({f: public(ours)})},
        ).fetchone()
        if gone:
            c.execute("UPDATE claims SET state = 'not_needed' WHERE task_id = %s AND state = 'active'", (gone["id"],))
            audit(c, "system", "check_withdrawn", {"version_id": v["id"], "field": f})


def corrected_before(c: Conn, version_id: str) -> bool:
    """Was a number of this form decided more than once by reviewers? Then one reviewer alone may not type every number: else
    a correction that causes doubt about the whole form would open all the others to the same person."""
    return c.execute("""SELECT 1 FROM tasks t, jsonb_object_keys(t.result) f WHERE t.version_id = %s AND t.state = 'resolved'
                          AND t.kind IN ('number', 'whole_form') GROUP BY f HAVING count(*) > 1 LIMIT 1""", (version_id,)).fetchone() is not None
