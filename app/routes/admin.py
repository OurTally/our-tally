"""Admin work. Every change needs a written reason, and the change and reason go in the public audit log."""
import secrets
from typing import Annotated

from fastapi import APIRouter, Path
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import health, opening, settle, tasks, waiting
from app.auth import hash_secret
from app.db import Conn, Row, audit, tx
from app.jobs import LAST, OTHER_TASKS, enqueue
from app.routes import admin_elections, admin_people
from app.routes.admin_access import Admin, Reason, need_admin
from app.tasks import fail

__all__ = ["Admin", "Reason", "need_admin", "router"]
router = APIRouter()
router.include_router(admin_elections.router)
router.include_router(admin_people.router)


class Switch(Reason):
    on: bool


# Overview ---------------------------------------------------------------------------------------------------

OVERVIEW = {
    "queues": """SELECT queue_name AS queue, status::text, count(*) AS jobs FROM procrastinate_jobs
        WHERE status IN ('todo', 'doing') GROUP BY 1, 2 ORDER BY 1, 2""",
    "failed_jobs": """SELECT j.id, j.queue_name AS queue, v.id AS version_id, v.form_id, v.failed_reason
        FROM procrastinate_jobs j JOIN form_versions v ON v.id = j.args->>'version_id' AND v.generation = (j.args->>'generation')::int
        WHERE j.status = 'failed' ORDER BY j.id DESC LIMIT 100""",
    "tasks": """SELECT kind, reason, state::text, count(*) AS tasks, min(created_at) AS oldest FROM tasks
        WHERE state IN ('open', 'reviewer') AND reason <> 'known' GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""",
    "waiting_changes": """SELECT id, election_id, kind, sent_by, created_at, CASE jsonb_typeof(payload) WHEN 'array'
        THEN jsonb_path_query_array(payload, '$[0 to 19]') ELSE payload END AS first_rows,
        CASE jsonb_typeof(payload) WHEN 'array' THEN jsonb_array_length(payload) ELSE 1 END AS rows
        FROM setup_changes WHERE state = 'waiting' ORDER BY created_at LIMIT 100""",
    # From app/recheck.py: files that IEBC may have replaced since we took them in, and files that never were on its site.
    "source_questions": """SELECT at, action, detail - 'salt' AS detail,
        (SELECT form_id FROM form_versions WHERE id = detail->>'version_id') AS form_id FROM audit_log WHERE action IN ('source_question', 'source_mismatch') ORDER BY seq DESC LIMIT 50""",
    "open_elections": """SELECT id, name, (SELECT count(*) FROM seats WHERE election_id = e.id AND opened_at IS NULL) AS closed_seats
        FROM elections e WHERE status = 'open' ORDER BY held_on DESC, id LIMIT 20""",
    "staff": "SELECT id, handle, role, suspended, passkeys <> '[]' AS has_passkey FROM staff ORDER BY handle",
    "service_accounts": "SELECT client_id AS id, name, active, scopes FROM service_accounts ORDER BY name",
}
DRAFT_PROBLEMS = 50  # shown for each draft election; problem_count says how many there are
TOTALS = {
    # One mark is one task opened by people's reports, however many people sent them.
    "marks": """SELECT count(*) FILTER (WHERE state = 'open') AS checking, count(*) FILTER (WHERE state = 'reviewer') AS with_reviewer,
        min(first_at) AS oldest FROM (SELECT t.id, t.state, min(r.at) AS first_at FROM tasks t JOIN reports r ON r.task_id = t.id
        WHERE t.state IN ('open', 'reviewer') GROUP BY t.id) m""",
    "helpers": """SELECT count(*) AS started, count(*) FILTER (WHERE trusted AND NOT suspended) AS trusted,
        count(*) FILTER (WHERE suspended) AS suspended, (SELECT count(DISTINCT helper_id) FROM helper_sessions
        WHERE last_seen_at > now() - interval '30 minutes') AS active_now FROM helpers""",
    "known_items": "SELECT count(*) AS open FROM tasks WHERE reason = 'known' AND state = 'open'",
    "spending": """SELECT coalesce(sum(usd), 0)::float AS usd_total,
        coalesce(sum(usd) FILTER (WHERE at > now() - interval '24 hours'), 0)::float AS usd_last_24_hours,
        count(*) FILTER (WHERE NOT ok) AS failed_calls FROM costs""",
}


@router.get("/admin/overview")
def overview(admin: Admin) -> Row:
    with tx() as c:
        ids = c.execute("SELECT id FROM elections WHERE status = 'draft' ORDER BY held_on, id LIMIT 20").fetchall()
        reports = [opening.setup_report(c, r["id"]) for r in ids]
        drafts = [r["election"] | {k: r[k] for k in ("loaded", "problem_count")} | {"problems": r["problems"][:DRAFT_PROBLEMS]}
                  for r in reports]
        lists: Row = {name: c.execute(sql).fetchall() for name, sql in OVERVIEW.items()}
        return lists | {"drafts": drafts} | {name: c.execute(sql).fetchone() for name, sql in TOTALS.items()}


# Settings ---------------------------------------------------------------------------------------------------

X = Annotated[int, Field(ge=2, le=9)]
Few = Annotated[int, Field(ge=1, le=5)]


class AnswersNeeded(BaseModel):
    model_config = ConfigDict(extra="forbid")
    normal: Annotated[int, Field(ge=1, le=9)] | None = None
    close_or_disputed: X | None = None


class ReviewersNeeded(BaseModel):
    model_config = ConfigDict(extra="forbid")
    normal: Few | None = None
    close_or_disputed: Few | None = None


class Changes(Reason):
    answers_needed: AnswersNeeded | None = None
    reviewers_needed: ReviewersNeeded | None = None
    max_answers: int | None = Field(default=None, ge=2, le=25)
    new_helper_known_items: int | None = Field(default=None, ge=1, le=tasks.KNOWN_WINDOW)
    flags_needed: int | None = Field(default=None, ge=2, le=9)
    uploads_on: bool | None = None
    recheck_sources_on: bool | None = None
    maintenance_on: bool | None = None
    read_original_on: bool | None = None
    ai_daily_limit_usd: float | None = Field(default=None, ge=0, le=1000, allow_inf_nan=False)
    sample_forms: int | None = Field(default=None, ge=0, le=10_000, description="For elections opened after this")
    checks_open: int | None = Field(default=None, ge=0, le=100_000)


def save_settings(c: Conn, new: Row, reason: str) -> Row:
    """Change settings and log the old and new values. Returns every setting."""
    now = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings ORDER BY key FOR UPDATE")}
    new = {k: now[k] | v if isinstance(v, dict) else v for k, v in new.items()}
    after = now | new
    if max(after["answers_needed"].values()) > after["max_answers"]:
        fail(422, "max_too_low", "max_answers must be at least as high as the answers needed.")
    changed = {k: v for k, v in new.items() if now[k] != v}
    for key, value in changed.items():
        c.execute("UPDATE settings SET value = %s, changed_at = now() WHERE key = %s", (Jsonb(value), key))
    if "answers_needed" in changed:
        raise_open_tasks(c, after["answers_needed"])
    if changed:
        audit(c, "admin", "settings_changed", {"old": {k: now[k] for k in changed}, "new": changed, "reason": reason})
    return after


def raise_open_tasks(c: Conn, x: Row) -> None:
    """Open tasks move up to a higher X. A lower X is only for new tasks: a task never gets easier. Settled numbers
    keep the X they were settled with."""
    wanted = "CASE WHEN disputed THEN %(close_or_disputed)s ELSE %(normal)s END"
    c.execute(f"SELECT 1 FROM tasks WHERE state = 'open' AND answers_needed < {wanted} ORDER BY id FOR UPDATE", x)
    c.execute(f"""UPDATE tasks SET answers_needed = {wanted}, max_answers = greatest(max_answers, {wanted})
                  WHERE state = 'open' AND reason <> 'known' AND answers_needed < {wanted}""", x)


@router.get("/admin/settings")
def get_settings(admin: Admin) -> Row:
    with tx() as c:
        return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings ORDER BY key")}


@router.patch("/admin/settings")
def change_settings(body: Changes, admin: Admin) -> Row:
    with tx() as c:
        return save_settings(c, body.model_dump(exclude={"reason"}, exclude_none=True), body.reason)


@router.post("/admin/model-calls")
def model_calls(body: Switch, admin: Admin) -> Row:
    """An automatic pause, such as after the daily limit, is not ended by this switch. `paused` then says why, and until when."""
    with tx() as c:
        save_settings(c, {"model_calls_on": body.on}, body.reason)
        pause = c.execute("""SELECT value->>'why' AS why, (value->>'until')::timestamptz AS until FROM settings
                             WHERE key = 'ai_paused' AND (value->>'until')::timestamptz > now()""").fetchone()
    return {"on": body.on} | ({"paused": pause} if body.on and pause else {})


@router.post("/admin/invitations")
def invitations(body: Switch, admin: Admin) -> Row:
    with tx() as c:
        save_settings(c, {"invitations_on": body.on}, body.reason)
    return {"on": body.on}


# Jobs and the scraper ------------------------------------------------------------------------------------------

def must_be_open(c: Conn, version_id: str) -> None:
    if waiting.not_open(c, version_id):
        fail(409, "not_open_yet", "Forms are read once their seat is open.")


@router.post("/admin/jobs/{job_id}/retry")
def retry(job_id: Annotated[int, Path(lt=2**63)], body: Reason, admin: Admin) -> Row:
    """Read the whole form again from the start. A form that is counted keeps its votes: only the failed job runs again."""
    with tx() as c:
        job = c.execute(
            """SELECT queue_name, task_name, args->>'version_id' AS version_id, (args->>'generation')::int AS generation FROM procrastinate_jobs
               WHERE id = %s AND status = 'failed' AND args ? 'version_id'""", (job_id,)).fetchone()
        if not job:
            fail(404, "not_found", "No such failed job.")
        must_be_open(c, job["version_id"])
        version = settle.lock_version(c, job["version_id"])
        if not version or version["generation"] != job["generation"]:
            fail(409, "out_of_date", "This form was replaced, or is already being read again.")
        if version["votes_status"] in settle.COUNTED or job["task_name"] in OTHER_TASKS:
            taken = c.execute("UPDATE procrastinate_jobs SET status = 'aborted' WHERE id = %s AND status = 'failed'", (job_id,)).rowcount
            if not taken:  # another admin was first
                fail(404, "not_found", "No such failed job.")
            enqueue(c, job["task_name"], job["version_id"], job["generation"], LAST if job["task_name"] in OTHER_TASKS else 0)
            generation = job["generation"]
        else:
            generation = settle.reprocess(c, job["version_id"], body.reason)
        audit(c, "admin", "job_retried", {"version_id": job["version_id"], "queue": job["queue_name"], "generation": generation,
                                          "reason": body.reason})
    return {"version_id": job["version_id"], "generation": generation}


# The list of unfinished forms from app/health.py, which decides what stuck means, asked about one form.
IS_STUCK = health.STUCK[:health.STUCK.rindex("SELECT count(*)")] + "SELECT 1 FROM unfinished WHERE stuck AND id = %s"


@router.post("/admin/versions/{version_id}/restart")
def restart(version_id: str, body: Reason, admin: Admin) -> Row:
    """Read a stuck form again from the start. Refused while a job or a task can still move it on."""
    with tx() as c:
        must_be_open(c, version_id)
        if not settle.lock_version(c, version_id):
            fail(409, "out_of_date", "This form was replaced, or does not exist.")
        if not c.execute(IS_STUCK, (settle.NOT_USABLE, version_id)).fetchone():
            fail(409, "not_stuck", "This form is finished, or something is still working on it.")
        generation = settle.reprocess(c, version_id, body.reason)
        audit(c, "admin", "form_restarted", {"version_id": version_id, "generation": generation, "reason": body.reason})
    return {"version_id": version_id, "generation": generation}


@router.post("/admin/versions/{version_id}/retally")
def retally(version_id: str, body: Reason, admin: Admin) -> Row:
    """Tally one form again from the start. Every earlier answer is set aside, and its votes leave the tally until it is settled."""
    with tx() as c:
        must_be_open(c, version_id)
        generation = settle.retally(c, version_id, body.reason)
        if generation is None:
            fail(409, "out_of_date", "This form was replaced, or is already being read again.")
    return {"version_id": version_id, "generation": generation}


class Account(Reason):
    active: bool | None = None
    new_secret: bool = False


@router.patch("/admin/service-accounts/{client_id}")
def service_account(client_id: str, body: Account, admin: Admin) -> Row:
    """Switch the scraper off or on, or replace its secret. A new secret is shown once. Old tokens stop working."""
    secret = secrets.token_urlsafe(32) if body.new_secret else None
    with tx() as c:
        row = c.execute(
            """UPDATE service_accounts SET active = coalesce(%s, active), secret_hash = coalesce(%s, secret_hash)
               WHERE client_id = %s RETURNING name, active""",
            (body.active, hash_secret(secret) if secret else None, client_id)).fetchone()
        if not row:
            fail(404, "not_found", "No such account.")
        if secret or not row["active"]:
            c.execute("DELETE FROM service_tokens WHERE client_id = %s", (client_id,))
        audit(c, "admin", "service_account_changed",
              {"name": row["name"], "active": row["active"], "secret_replaced": body.new_secret, "reason": body.reason})
    return {"active": row["active"]} | ({"client_secret": secret} if secret else {})
