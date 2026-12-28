"""Forms of a seat that is not open yet are stored, but not read. All of them get their job when the seat opens."""
from app.db import Conn

# The election named when a file `v` was uploaded, for one that has no form yet.
NAMED = """(SELECT l.detail->>'election_id' FROM audit_log l
      WHERE l.action = 'file_received' AND l.detail->>'version_id' = v.id LIMIT 1)"""
# True for a file `v` whose seat is not open, or that has no form yet and belongs to a draft.
NOT_OPEN = f"""CASE WHEN v.form_id IS NOT NULL THEN seat_is_closed(v.form_id)
    ELSE EXISTS (SELECT 1 FROM elections e WHERE e.status = 'draft' AND e.id = {NAMED}) END"""


def is_draft(c: Conn, election_id: str) -> bool:
    return c.execute("SELECT 1 FROM elections WHERE id = %s AND status = 'draft'", (election_id,)).fetchone() is not None


def not_open(c: Conn, version_id: str) -> bool:
    """The answer holds until this transaction ends. Ask before locking a form: whoever opens a seat locks the election
    and the seat first."""
    v = c.execute(f"""SELECT f.seat_id, s.opened_at, coalesce(f.election_id, {NAMED}) AS election_id
                      FROM form_versions v LEFT JOIN forms f ON f.id = v.form_id LEFT JOIN seats s ON s.id = f.seat_id
                      WHERE v.id = %s""", (version_id,)).fetchone()
    if not v or not v["election_id"] or v["opened_at"]:  # an open seat stays open
        return False
    election = c.execute("SELECT status FROM elections WHERE id = %s FOR SHARE", (v["election_id"],)).fetchone()
    if v["seat_id"]:
        seat = c.execute("SELECT opened_at FROM seats WHERE id = %s FOR SHARE", (v["seat_id"],)).fetchone()
        return bool(seat and not seat["opened_at"])
    return bool(election and election["status"] == "draft")


# One statement for all of them: app.jobs.enqueue takes a lock for each job, too many for one transaction. The seats are
# locked, so nobody can link another file to them at this moment. Files without a form wait only for the election.
QUEUE_ALL = """
  WITH held AS (
    SELECT v.id, v.generation FROM forms f JOIN form_versions v ON v.id = f.current_version_id
      WHERE f.seat_id = ANY(%(seats)s) AND v.votes_status = 'received' AND v.failed_reason IS NULL
    UNION SELECT v.id, v.generation FROM audit_log l JOIN form_versions v ON v.id = l.detail->>'version_id'
      WHERE l.action = 'file_received' AND l.detail->>'election_id' = %(e)s::text AND v.form_id IS NULL
        AND v.votes_status = 'received' AND v.failed_reason IS NULL),
  jobs AS (SELECT id, generation, 'preprocess:' || id || ':' || generation AS lock FROM held)
  SELECT procrastinate_defer_jobs_v2(array_agg(ROW('preprocess', 'preprocess', 0, lock, lock,
    jsonb_build_object('version_id', id, 'generation', generation), NULL, NULL)::procrastinate_job_to_defer_v2)) FROM jobs
  WHERE NOT EXISTS (SELECT 1 FROM procrastinate_jobs j WHERE j.queueing_lock = jobs.lock AND j.status = 'todo')
  HAVING count(*) > 0"""


def queue_held(c: Conn, seat_ids: list[int], election_id: str | None = None) -> None:
    """With an election: also its files that have no form yet."""
    c.execute(QUEUE_ALL, {"seats": seat_ids, "e": election_id})
