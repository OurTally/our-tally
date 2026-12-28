"""Writing decided values to `field_results`. The changes to a counted form wait in `proposed_results`."""
from psycopg.types.json import Jsonb

from app.checks import Value
from app.db import Conn, Row, audit
from app.settling.base import COUNTED, public, saved_rows


def decide(c: Conn, v: Row, task: Row, fields: list[str], read: dict[str, Value], by: str, reason: str) -> None:
    """Save decided values: as results, or as proposals when they would change a number that is counted now."""
    accepted, proposed = saved_rows(c, "field_results", v["id"]), saved_rows(c, "proposed_results", v["id"])
    for f, x in read.items():
        old = accepted.get(f)
        latest = proposed.get(f, old)
        if by == "people" and latest and latest["settled_by"] == "reviewer":
            # People cannot overrule a reviewer. Closing their check can still change the form's public status, so it is logged.
            if f not in proposed:
                audit(c, "reviewer", "settled", {"version_id": v["id"], "field": f, "new": public(latest["read"]),
                                                 "reason": "people finished their check, and the reviewer's decision stands"})
            continue
        row = {"version_id": v["id"], "field": f, **public(x), "settled_by": by, "task_id": task["id"], "reason": reason,
               "answers_needed": task["answers_needed"] if by == "people" else None}  # fmt: skip
        if old and f in fields and v["votes_status"] in COUNTED and not _same_number(old["read"], x):
            c.execute(
                """INSERT INTO proposed_results (version_id, field, as_written, value, mark, settled_by, task_id, reason,
                     answers_needed) VALUES (%(version_id)s, %(field)s, %(as_written)s, %(value)s, %(mark)s, %(settled_by)s,
                     %(task_id)s, %(reason)s, %(answers_needed)s)
                   ON CONFLICT (version_id, field) DO UPDATE SET as_written = excluded.as_written, value = excluded.value,
                     mark = excluded.mark, settled_by = excluded.settled_by, task_id = excluded.task_id,
                     reason = excluded.reason, answers_needed = excluded.answers_needed, at = now()""",
                row,
            )
        else:
            c.execute("DELETE FROM proposed_results WHERE version_id = %s AND field = %s", (v["id"], f))
            accept(c, row, old, is_vote=f in fields)


def _same_number(a: Value, b: Value) -> bool:
    """ "045" and "45" are the same vote."""
    return a.says == b.says


def accept(c: Conn, new: Row, old: Row | None, is_vote: bool) -> None:
    """Write one decided value to field_results, with its correction and audit row."""
    c.execute(
        """INSERT INTO field_results (version_id, field, as_written, value, mark, settled_by, task_id, answers_needed, reading_ids, from_version)
           VALUES (%(version_id)s, %(field)s, %(as_written)s, %(value)s, %(mark)s, %(settled_by)s, %(task_id)s,
             %(answers_needed)s, %(reading_ids)s, %(from_version)s)
           ON CONFLICT (version_id, field) DO UPDATE SET as_written = excluded.as_written, value = excluded.value,
             mark = excluded.mark, settled_by = excluded.settled_by, task_id = excluded.task_id, reading_ids = excluded.reading_ids, from_version = excluded.from_version,
             answers_needed = excluded.answers_needed, under_review = false, settled_at = now()""",
        {"reading_ids": None, "from_version": None} | new,
    )
    value = Value(new["as_written"], new["value"], new["mark"])
    detail = {"version_id": new["version_id"], "field": new["field"], "new": public(value), "reason": new["reason"]}
    # Details can be text, so for them the writing itself is compared.
    if old and (not _same_number(old["read"], value) or (not is_vote and old["as_written"] != value.as_written)):
        detail["old"] = public(old["read"])
        c.execute(
            """INSERT INTO corrections (version_id, field, old, new, reason, decided_by, task_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (new["version_id"], new["field"], Jsonb(detail["old"]), Jsonb(detail["new"]), new["reason"], new["settled_by"],
             new["task_id"]),
        )  # fmt: skip
    audit(c, new["settled_by"], "corrected" if "old" in detail else "settled", detail)


def accept_proposals(c: Conn, version_id: str) -> None:
    accepted = saved_rows(c, "field_results", version_id)
    for f, row in sorted(saved_rows(c, "proposed_results", version_id).items()):
        accept(c, row, accepted.get(f), is_vote=True)
    c.execute("DELETE FROM proposed_results WHERE version_id = %s", (version_id,))
