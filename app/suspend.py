"""When a reviewer is suspended, or a volunteer is suspended or no longer trusted, the numbers they helped to settle are
checked again. The votes stay counted meanwhile, marked under review.

A volunteer may have helped with thousands of numbers. So losing trust only sets `helpers.recheck_due`, and a job
(app/upkeep.py) opens the checks, a few in each transaction."""
from app import settle
from app.db import Conn, Row
from app.tasks import same

BATCH = 50
# `resting`: the numbers that still rest on that task. One decided again since then does not depend on this person any more.
DONE = """SELECT t.*, v.form_id, f.current_version_id = v.id AS current,
    ARRAY(SELECT field FROM field_results WHERE version_id = t.version_id AND task_id = t.id
      UNION SELECT field FROM proposed_results WHERE version_id = t.version_id AND task_id = t.id) AS resting"""
FORMS = "JOIN form_versions v ON v.id = t.version_id LEFT JOIN forms f ON f.id = v.form_id"
AMONG = "(%(tasks)s::text[] IS NULL OR t.id = ANY(%(tasks)s))"
BY_REVIEWER = f"""{DONE}, {same('r.decision')} = {same('t.result')} AS decided
  FROM review_cases r JOIN tasks t ON t.id = r.task_id {FORMS}
  WHERE r.staff_id = %(person)s AND r.decision IS NOT NULL AND {AMONG} ORDER BY r.decided_at DESC LIMIT %(most)s"""
# Only what fewer than X people we still trust agreed on, and what is not being checked again already. In no order: then the
# LIMIT ends the search early.
BY_VOLUNTEER = f"""SELECT *, true AS decided FROM (
    {DONE}, ARRAY(SELECT l.field FROM tasks l WHERE l.version_id = t.version_id AND l.state IN ('open', 'reviewer')
        AND l.reason <> 'known' AND (l.reason <> 'audit' OR l.disputed)) AS asked
    FROM claims k JOIN tasks t ON t.id = k.task_id AND t.state = 'agreed' {FORMS}
    WHERE k.helper_id = %(person)s AND k.counts AND k.state = 'answered' AND {same('k.answer')} = {same('t.result')}
      AND {AMONG} AND t.answers_needed > (SELECT count(*) FROM counted_answers a JOIN claims x ON x.id = a.id
        JOIN helpers h ON h.id = x.helper_id AND h.trusted
        WHERE a.task_id = t.id AND {same('a.answer')} = {same('t.result')})) q
  WHERE current AND NOT 'whole_form' = ANY(asked) AND NOT resting <@ asked LIMIT %(most)s"""


def check_again(c: Conn, work: str, person_id: str, most: int | None = None) -> list[Row]:
    """Open a check for each number this person settled. Returns all that `work` finds, and for each whether a check was
    opened. Call it before anything else locks a task: forms are always locked first, B forms before station forms."""
    done = c.execute(work, {"person": person_id, "most": most, "tasks": None}).fetchall()
    c.execute("SELECT 1 FROM forms WHERE id = ANY(%s) ORDER BY station_id IS NOT NULL, id FOR NO KEY UPDATE",
              ([t["form_id"] for t in done],))
    # Again: someone may have decided before we had the locks.
    now = {t["id"]: t for t in c.execute(work, {"person": person_id, "most": most, "tasks": [t["id"] for t in done]})}
    return [{"task_id": t["id"], "version_id": t["version_id"], "field": t["field"],
             "opened": t["id"] in now and _open(c, now[t["id"]])} for t in done]


def restore_files(c: Conn, staff_id: str) -> int:
    """Files that this reviewer declared not usable are current again, and people are asked about the whole form. Call it
    before `check_again`: it locks the forms of everything the reviewer decided, in the usual order."""
    c.execute("""SELECT 1 FROM forms WHERE id IN (SELECT v.form_id FROM review_cases r JOIN tasks t ON t.id = r.task_id
                   JOIN form_versions v ON v.id = t.version_id WHERE r.staff_id = %s AND r.decision IS NOT NULL)
                 ORDER BY station_id IS NOT NULL, id FOR NO KEY UPDATE""", (staff_id,))
    files = c.execute("""SELECT DISTINCT t.version_id FROM review_cases r JOIN tasks t ON t.id = r.task_id
                         WHERE r.staff_id = %s AND r.decision->'not_usable' = 'true' AND t.state = 'resolved' AND t.result IS NULL""",
                      (staff_id,)).fetchall()
    return sum(settle.restore_version(c, f["version_id"], "The decision that it cannot be used is checked again.") for f in files)


def check_next(c: Conn) -> bool:
    """One small step of the job: the next volunteer with checks to open. False: there is none."""
    helper = c.execute("SELECT id FROM helpers WHERE recheck_due ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED").fetchone()
    if not helper:
        return False
    if not check_again(c, BY_VOLUNTEER, helper["id"], BATCH):
        c.execute("UPDATE helpers SET recheck_due = false WHERE id = %s", (helper["id"],))
    return True


def _open(c: Conn, old: Row) -> bool:
    if not (old["current"] and old["decided"] and old["resting"]):
        return False
    if old["kind"] != "whole_form" or set(old["resting"]) == old["result"].keys():
        return _ask(c, old, old["kind"], old["field"])
    # Some numbers were decided again since, perhaps by a reviewer: those stand.
    opened = [_ask(c, old, "number", f) for f in sorted(old["resting"])]
    return any(opened)


def _ask(c: Conn, old: Row, kind: str, field: str) -> bool:
    """Ask as a doubt: a report would be refused on a number that was reported before. The new check is never easier than
    the old one was. A plain check (`audit`) that was already open becomes a doubt too."""
    task_id = settle.open_task(c, old["version_id"], kind, field, "doubt")
    if task_id:
        c.execute("""UPDATE tasks SET disputed = disputed OR %(d)s OR reason = 'audit',
                       answers_needed = greatest(answers_needed, %(x)s),
                       max_answers = greatest(max_answers, %(x)s, %(most)s) WHERE id = %(id)s""",
                  {"d": old["disputed"], "x": old["answers_needed"], "most": old["max_answers"], "id": task_id})
    return task_id is not None
