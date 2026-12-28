"""Replacing a form's file, rejecting it, or reading it again."""
from psycopg.types.json import Jsonb

from app import derived
from app.db import Conn, Row, audit
from app.jobs import enqueue
from app.settling.accepting import accept_proposals
from app.settling.asking import add_task, open_task
from app.settling.base import (
    COUNTED,
    LIVE,
    NOT_USABLE,
    OWN_FLAGS,
    READING,
    is_rejected,
    lock_version,
    public,
    saved_rows,
    set_status,
    vote_fields,
)
from app.settling.state import update_form


def _cancel_work(c: Conn, v: Row) -> None:
    """Cancel a version's open tasks and claims, and forget comparisons with it."""
    if v["area_id"] is not None:
        derived.lock_stations(c, v)  # a station that settles now may be writing one of these comparisons
    ids = c.execute(
        """UPDATE tasks SET state = 'cancelled', closed_at = now()
           WHERE version_id = %s AND state IN ('open', 'reviewer') RETURNING id""",
        (v["id"],),
    ).fetchall()
    c.execute(
        "UPDATE claims SET state = 'not_needed' WHERE task_id = ANY(%s) AND state = 'active'", ([r["id"] for r in ids],)
    )
    c.execute("DELETE FROM comparisons WHERE version_id = %s OR a_version_id = %s", (v["id"], v["id"]))


def make_current(c: Conn, form_id: str, version_id: str) -> None:
    """Point a form at a version, matching the version to the form. The old version keeps its history but is no longer
    counted. The caller enqueues the work for a new version. A version a reviewer rejected never returns to the same
    form, but can be moved to another one, where it is read again."""
    seen = c.execute("SELECT form_id FROM form_versions WHERE id = %s", (version_id,)).fetchone()
    if seen is None:
        raise LookupError(version_id)
    forms = {r["id"]: r for r in c.execute(
        "SELECT * FROM forms WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", ([form_id, seen["form_id"]],)
    )}  # fmt: skip
    if form_id not in forms:
        raise LookupError(form_id)
    form = forms[form_id]
    versions = {r["id"]: r for r in c.execute(
        "SELECT * FROM form_versions WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", ([version_id, form["current_version_id"]],)
    )}  # fmt: skip
    new, old = versions[version_id], versions.get(form["current_version_id"])
    if new["form_id"] != seen["form_id"]:
        raise RuntimeError(f"{version_id} was matched by someone else at the same moment; try again")
    same_form, moved = new["form_id"] == form_id, new["form_id"] not in (None, form_id)
    if old is new or (not moved and is_rejected(new)):
        return
    if moved and forms[new["form_id"]]["current_version_id"] == version_id:
        raise ValueError(f"{version_id} is the current version of another form; reject it there first")
    if old:
        _cancel_work(c, old | {"area_id": form["area_id"], "seat_id": form["seat_id"]})
    c.execute("UPDATE form_versions SET form_id = %s WHERE id = %s", (form_id, version_id))
    c.execute("UPDATE forms SET current_version_id = %s WHERE id = %s", (version_id, form_id))
    audit(c, "system", "form_replaced" if old else "form_received",
          {"form_id": form_id, "version_id": version_id, "replaced": old["id"] if old else None})  # fmt: skip
    _refresh(c, form)
    if moved:
        reprocess(c, version_id, "moved to another form")
    elif same_form and new["votes_status"] not in ("ai_agreed", "people_confirmed"):
        # It was replaced and lost its open work, or it was never current and so never read.
        reprocess(c, version_id, "an earlier file was published again")
    elif same_form and form["station_id"] is not None:
        v = lock_version(c, version_id)
        assert v
        update_form(c, v, vote_fields(c, version_id))  # the register may have changed since this file was counted


def let_go(c: Conn, *version_ids: str) -> None:
    """Take files off their forms, so that each can be put on another one in this transaction. The forms must be locked."""
    for v in [lock_version(c, x) for x in sorted(version_ids)]:
        assert v
        _cancel_work(c, v)
    c.execute("UPDATE forms SET current_version_id = NULL WHERE current_version_id = ANY(%s)", (list(version_ids),))


READ_AGAIN = ("ai", "iebc")  # what no person decided


def _refresh(c: Conn, form: Row) -> None:
    if form["station_id"] is not None:
        derived.refresh_for_station(c, form["station_id"], form["seat_id"])


def reject_version(c: Conn, version_id: str, reason: str, decided_by: str) -> None:
    """A reviewer found the file unusable: its form then has no current version, so its votes are no longer counted.
    Nothing is deleted. `reason` and `decided_by` are published. A version that is not current is left alone."""
    v = lock_version(c, version_id)
    if v is None or is_rejected(v):
        return
    _cancel_work(c, v)
    c.execute("UPDATE form_versions SET failed_reason = %s WHERE id = %s", (NOT_USABLE + reason, version_id))
    c.execute("UPDATE forms SET current_version_id = NULL WHERE id = %s", (v["form_id"],))
    audit(c, decided_by, "form_not_usable", {"form_id": v["form_id"], "version_id": version_id, "reason": reason})
    _refresh(c, v)


def restore_version(c: Conn, version_id: str, reason: str) -> bool:
    """Take back that a file is not usable, because the reviewer who said so is no longer trusted. It is current again,
    and people are asked about the whole form. Its votes are not counted before that is settled. `reason` is published.
    False: nothing changed, because the file is not marked so, or another file has taken its place."""
    seen = c.execute("SELECT form_id FROM form_versions WHERE id = %s", (version_id,)).fetchone()
    if seen is None or seen["form_id"] is None:
        return False
    form = c.execute("SELECT * FROM forms WHERE id = %s FOR NO KEY UPDATE", (seen["form_id"],)).fetchone()
    v = c.execute("SELECT * FROM form_versions WHERE id = %s FOR NO KEY UPDATE", (version_id,)).fetchone()
    assert form and v
    if not is_rejected(v) or v["form_id"] != form["id"] or form["current_version_id"] is not None:
        return False
    c.execute("UPDATE form_versions SET failed_reason = NULL WHERE id = %s", (version_id,))
    c.execute("UPDATE forms SET current_version_id = %s WHERE id = %s", (version_id, form["id"]))
    if form["station_id"] is not None:
        set_status(c, version_id, "needs_people")  # before the task: a counted form would stay counted
    audit(c, "system", "form_usable_again", {"form_id": form["id"], "version_id": version_id, "reason": reason})
    open_task(c, version_id, "whole_form", "whole_form", "doubt")
    if form["area_id"] is not None:
        derived.compare_form(c, version_id)
    _refresh(c, form)
    return True


def reprocess(c: Conn, version_id: str, reason: str) -> int:
    """Read a version again from the start, and return its new generation. AI's results are removed, so the form is
    not counted until it settles again. What people or a reviewer decided is kept, and unanswered marks are asked again
    in new tasks, so late answers to the old ones change nothing. `reason` is published.
    A replaced or rejected version is left alone."""
    v = lock_version(c, version_id)
    if v is None or (v["form_id"] is None and is_rejected(v)):
        row = c.execute("SELECT generation FROM form_versions WHERE id = %s", (version_id,)).fetchone()
        if row is None:
            raise LookupError(version_id)
        return int(row["generation"])
    generation = int(v["generation"]) + 1
    unanswered = _unanswered(c, v)
    _cancel_work(c, v)
    accept_proposals(c, version_id)  # the form is not counted now, so decisions no longer have to wait
    removed = {f: public(r["read"]) for f, r in saved_rows(c, "field_results", version_id).items() if r["settled_by"] in READ_AGAIN}
    c.execute("DELETE FROM field_results WHERE version_id = %s AND settled_by = ANY(%s::settled_by[])", (version_id, list(READ_AGAIN)))
    c.execute("DELETE FROM derived_rows WHERE version_id = %s", (version_id,))
    flags = [f for f in v["flags"] if f not in (*OWN_FLAGS, *derived.BAD_SUMS)]
    c.execute(
        """UPDATE form_versions SET generation = %s, votes_status = 'received', details_status = 'waiting',
             flags = %s, failed_reason = NULL WHERE id = %s""",
        (generation, flags, version_id),
    )
    enqueue(c, "preprocess", version_id, generation)
    audit(c, "system", "read_again", {"version_id": version_id, "generation": generation, "reason": reason, "removed": removed})
    for t in unanswered:
        task_id = add_task(c, version_id, t["kind"], t["field"], t["reason"], t["with_reviewer"], t["answers_needed"], t["priority"])
        c.execute(
            """UPDATE tasks SET printed = %(p)s, disputed = disputed OR %(d)s,
                 ai_look = coalesce(ai_look, CASE WHEN %(a)s::text IS NOT NULL THEN 'waiting' END) WHERE id = %(id)s""",
            {"p": Jsonb(t["printed"]), "d": t["disputed"], "a": t["ai_look"], "id": task_id},
        )
        c.execute("UPDATE reports SET task_id = %s WHERE task_id = %s", (task_id, t["id"]))
    _refresh(c, v)
    return generation


def retally(c: Conn, version_id: str, reason: str) -> int | None:
    """An admin asks for a form to be tallied again as if it had just arrived: also what volunteers and reviewers decided about
    its votes is set aside. Everything stays in the public log, with `reason`. The form is not counted until it settles again,
    and AI may spend on it what a new form may (app/workers/spending.py). An open report still gets its answer.
    None: the form was replaced or rejected, or AI is already reading it."""
    v = lock_version(c, version_id)
    if v is None or is_rejected(v) or v["votes_status"] in READING:
        return None
    fields = vote_fields(c, version_id)
    typed = {f: public(r["read"]) for f, r in saved_rows(c, "field_results", version_id).items() if f in fields and r["settled_by"] != "ai"}
    c.execute("DELETE FROM proposed_results WHERE version_id = %s", (version_id,))
    c.execute("DELETE FROM field_results WHERE version_id = %s AND field = ANY(%s) AND settled_by <> 'ai'", (version_id, fields))
    c.execute("UPDATE form_versions SET over_approved = NULL, prep = prep - 'wrong_sum' WHERE id = %s", (version_id,))
    audit(c, "admin", "form_retallied", {"version_id": version_id, "reason": reason, "removed": typed})
    return reprocess(c, version_id, reason)


def _unanswered(c: Conn, v: Row) -> list[Row]:
    """The checks that must survive a new reading: marks, doubts about a form that was counted, and doubts about
    numbers people decided. AI's own doubts are dropped, because it reads again, and so are differences from a derived form:
    the new reading is compared with it afresh. A mark whose task was cancelled when
    the file was replaced still waits for its answer, unless a reviewer rejected the file."""
    decided = [f for f, r in saved_rows(c, "field_results", v["id"]).items() if r["settled_by"] not in READ_AGAIN]
    return c.execute(
        f"""SELECT t.*, t.state = 'reviewer' AS with_reviewer FROM tasks t WHERE version_id = %(v)s AND (({LIVE}
              AND ((reason NOT IN ('doubt', 'derived_mismatch') AND (reason <> 'audit' OR disputed)) OR field = ANY(%(decided)s) OR (kind IN ('station', 'whole_form') AND %(counted)s)
                   OR EXISTS (SELECT 1 FROM reports r WHERE r.task_id = t.id)))
            OR (state = 'cancelled' AND NOT %(rejected)s AND EXISTS (SELECT 1 FROM reports r WHERE r.task_id = t.id)))
            ORDER BY t.created_at, t.id""",
        {"v": v["id"], "decided": decided, "counted": v["votes_status"] in COUNTED, "rejected": is_rejected(v)},
    ).fetchall()
