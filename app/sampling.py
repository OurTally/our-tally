"""Asks people to check counted numbers that gave AI trouble: one of its readings said something else. Volunteers have only
minutes, so a number that AI read the same way every time is not asked about. Close races come first; doubts and marks
come before all of these. Votes stay counted meanwhile.

An admin can also order a random sample (`sample_forms`, normally 0), which asks about every number on its forms and works
out how often the AI was wrong. The sample cannot be predicted, and can be proved later. Every station has a rank in every office:
    sha256("{seed} {office} {station code}")
and the stations with the lowest ranks are the sample. The hash of the seed, sha256(seed), and the size of the sample go
into the public log before any form is read. The seed itself follows when the election is closed.
A race is close when the gap between the first two candidates is smaller than the number of registered voters at
stations that are missing or not checked yet."""
import hashlib
import logging
import secrets
from math import sqrt

from app import settle
from app.checks import NOT_VOTES
from app.db import Conn, Row, audit, tx
from app.jobs import CHORE, queue

log = logging.getLogger("ourtally.sampling")
# Objected and disputed votes are in no total and mostly empty: volunteers get them only after a doubt or a mark. Turnout uses
# the register, so the registered voters on the paper need no check.
CHECKED = [f for f in settle.OTHER_VOTE_FIELDS if f not in (*NOT_VOTES, "registered")]  # and every candidate, also a blank one
PRIORITY = {"wrong_total": 2, "random": 3, "close": 4, "rest": 5}  # doubts and marks have 1 and 2
IS_CHECKED = "(starts_with(r.field, 'candidate_') OR r.field = ANY(%(checked)s))"
LIVE = "t.state IN ('open', 'reviewer') AND t.reason <> 'known'"

# Every station in every race it votes in, with its rank in the random order, and its current form.
PLACE = """place AS MATERIALIZED (
    SELECT s.id AS seat_id, s.office, st.registered_voters AS voters, f.current_version_id AS version_id,
      row_number() OVER (PARTITION BY s.office ORDER BY sha256(convert_to(%(seed)s || ' ' || s.office || ' ' || st.code, 'UTF8')))
        AS rank
    FROM stations st JOIN areas w ON w.id = st.ward_id JOIN areas co ON co.id = w.parent_id JOIN areas cy ON cy.id = co.parent_id
    JOIN seats s ON s.area_id IN (w.id, co.id, cy.id, cy.parent_id)
    LEFT JOIN forms f ON f.seat_id = s.id AND f.station_id = st.id
    WHERE st.election_id = %(e)s)"""

# `closeness`: the gap divided by the voters still to be checked. Below 1 the race is close; the lowest is the closest.
# Each table is read once and grouped by form. Looking up every number on its own takes minutes for the whole country.
TO_ASK = f"""WITH {PLACE},
  only_ai AS MATERIALIZED (  -- counted numbers to check that no person has settled
    SELECT r.version_id, array_agg(r.field) AS fields FROM field_results r JOIN form_versions v ON v.id = r.version_id
    WHERE v.votes_status = ANY(%(counted)s) AND r.settled_by = 'ai' AND {IS_CHECKED} GROUP BY 1),
  trouble AS MATERIALIZED (  -- of those, the numbers that one of the readings saw differently
    SELECT r.version_id, array_agg(DISTINCT r.field) AS fields FROM only_ai a JOIN field_results r USING (version_id)
    JOIN readings g ON g.version_id = r.version_id JOIN reading_values s ON s.reading_id = g.id AND s.field = r.field
    WHERE r.field = ANY(a.fields) AND s.value IS DISTINCT FROM r.value GROUP BY 1),
  asked AS MATERIALIZED (SELECT t.version_id, array_agg(t.field) AS fields FROM tasks t WHERE {LIVE} GROUP BY 1),
  slot AS MATERIALIZED (
    SELECT p.*, CASE WHEN p.rank <= %(forms)s THEN a.fields ELSE t.fields END AS to_check, coalesce(v.votes_status = ANY(%(counted)s), false) AS counted,
      coalesce(v.votes_status = ANY(%(counted)s), false) AND CASE WHEN p.rank <= %(forms)s THEN a.fields ELSE t.fields END IS NULL AS checked,
      coalesce('total_includes_rejected' = ANY(v.flags), false) AS wrong_total
    FROM place p LEFT JOIN form_versions v ON v.id = p.version_id LEFT JOIN only_ai a ON a.version_id = v.id
    LEFT JOIN trouble t ON t.version_id = v.id),
  votes AS (SELECT slot.seat_id, r.field, sum(r.value) AS votes FROM slot JOIN field_results r USING (version_id)
    WHERE slot.counted AND starts_with(r.field, 'candidate_') GROUP BY 1, 2),
  gap AS (SELECT seat_id, max(votes) FILTER (WHERE n = 1) - max(votes) FILTER (WHERE n = 2) AS gap
    FROM (SELECT *, row_number() OVER (PARTITION BY seat_id ORDER BY votes DESC NULLS LAST) AS n FROM votes) x GROUP BY 1),
  waiting AS (SELECT seat_id, sum(voters) FILTER (WHERE NOT checked) AS voters FROM slot GROUP BY 1),
  race AS (SELECT seat_id, gap::float / nullif(waiting.voters, 0) AS closeness FROM gap JOIN waiting USING (seat_id)),
  ask AS (SELECT slot.version_id, slot.seat_id, slot.rank, slot.wrong_total,
      ARRAY(SELECT f FROM unnest(slot.to_check) f WHERE f <> ALL (coalesce(asked.fields, '{{}}')) ORDER BY f) AS fields
    FROM slot LEFT JOIN asked USING (version_id)
    WHERE slot.to_check IS NOT NULL AND 'whole_form' <> ALL (coalesce(asked.fields, '{{}}')))
  SELECT version_id, fields,
    CASE WHEN wrong_total THEN 'wrong_total' WHEN rank <= %(forms)s THEN 'random' WHEN closeness < 1 THEN 'close' ELSE 'rest' END AS part
  FROM ask JOIN race USING (seat_id) WHERE fields <> '{{}}'
  ORDER BY wrong_total DESC, rank > %(forms)s, CASE WHEN rank > %(forms)s THEN least(closeness, 1) END, rank LIMIT %(room)s"""

# The numbers AI settled on the sample's forms, once for each form: also those that people have decided since.
REMEMBER = f"""WITH {PLACE}, r AS (
    SELECT DISTINCT ON (l.detail->>'version_id', x.key) l.detail->>'version_id' AS version_id, x.key AS field, x.value
    FROM place JOIN form_versions v ON v.id = place.version_id AND v.votes_status = ANY(%(counted)s)
    JOIN audit_log l ON l.detail->>'version_id' = v.id AND l.action = 'settled' AND l.actor = 'ai'
    CROSS JOIN LATERAL jsonb_each(l.detail->'values') x
    WHERE place.rank <= %(forms)s ORDER BY 1, 2, l.seq DESC)
  INSERT INTO sampled_numbers (version_id, field, value, mark)
  SELECT version_id, field, (value->>'value')::int, (value->>'mark')::mark FROM r WHERE {IS_CHECKED} ON CONFLICT DO NOTHING"""


@queue.periodic(cron="*/5 * * * *", periodic_id="check_counted_forms")
@queue.task(name="check_counted_forms", priority=CHORE, queue="preprocess", queueing_lock="check_counted_forms", lock="check_counted_forms")
def check_counted_forms(timestamp: int) -> None:
    with tx() as c:
        elections = c.execute("SELECT id, status FROM elections ORDER BY held_on, id").fetchall()
    for e in elections:
        if e["status"] == "closed":
            with tx() as c:
                reveal(c, e["id"])
        if e["status"] == "open":
            with tx() as c:
                promise(c, e["id"])
            log.info("%s: %s numbers sent to people for checking", e["id"], ask_people(e["id"]))


def promise(c: Conn, election_id: str) -> None:
    """Choose the seed, once, and publish its hash. Call it when an election opens, before the first form is read."""
    seed = secrets.token_hex(32)
    new = c.execute(
        """INSERT INTO sampling (election_id, seed, forms) SELECT %s, %s, value::int FROM settings WHERE key = 'sample_forms'
           ON CONFLICT DO NOTHING RETURNING forms""", (election_id, seed)).fetchone()  # fmt: skip
    if new:
        audit(c, "system", "sample_promised", {"election_id": election_id, "forms_for_each_office": new["forms"],
                                               "sha256_of_seed": hashlib.sha256(seed.encode()).hexdigest()})  # fmt: skip


def reveal(c: Conn, election_id: str) -> None:
    """After the election: publish the seed, so that anyone can work out the sample again."""
    s = c.execute("UPDATE sampling SET revealed_at = now() WHERE election_id = %s AND revealed_at IS NULL RETURNING seed",
                  (election_id,)).fetchone()  # fmt: skip
    if s:
        audit(c, "system", "sample_revealed", {"election_id": election_id, "seed": s["seed"]})


def ask_people(election_id: str) -> int:
    """Open checks until `checks_open` of them wait for people. One form may pass that limit when nothing else is open: else
    a limit below the numbers of one form would open no check, ever. Returns how many were opened."""
    opened = 0
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(7004)")  # one at a time, or two runs would pass the limit together
        s = c.execute("SELECT seed, forms FROM sampling WHERE election_id = %s", (election_id,)).fetchone()
        if s is None:
            raise LookupError(f"no sample was promised for {election_id}")
        args = {"e": election_id, **s, "checked": CHECKED, "counted": list(settle.COUNTED)}
        c.execute(REMEMBER, args)
        room = c.execute(
            """SELECT s.value::int - t.open AS n, t.open FROM settings s, (SELECT count(*) AS open FROM tasks
                 WHERE state = 'open' AND reason = 'audit' AND NOT disputed) t WHERE s.key = 'checks_open'""").fetchone()  # fmt: skip
        assert room
        if room["n"] <= 0:
            return 0
        for form in c.execute(TO_ASK, args | {"room": room["n"]}).fetchall():
            if opened + len(form["fields"]) > room["n"] and room["open"] + opened > 0:
                break  # a form is asked about as a whole, or not yet
            opened += _ask_about(form)
    return opened


def _ask_about(form: Row) -> int:
    """One small transaction for each form, so that nobody waits long for it."""
    with tx() as c:
        v = settle.lock_version(c, form["version_id"])
        if v is None or v["votes_status"] not in settle.COUNTED:
            return 0
        still = c.execute(
            f"""SELECT field FROM field_results r WHERE version_id = %s AND field = ANY(%s) AND settled_by = 'ai' AND NOT EXISTS
                (SELECT 1 FROM tasks t WHERE t.version_id = r.version_id AND {LIVE} AND t.field IN (r.field, 'whole_form'))""",
            (form["version_id"], form["fields"])).fetchall()  # fmt: skip
        asked = [settle.open_task(c, form["version_id"], "number", r["field"], "audit", priority=PRIORITY[form["part"]]) for r in still]
        return sum(a is not None for a in asked)


# How often the AI was wrong ----------------------------------------------------------------------------------

SAMPLE = """WITH number AS (
    SELECT s.office, n.version_id, v.failed_reason LIKE %(rejected)s AS rejected,
      f.current_version_id IS DISTINCT FROM v.id AS replaced,
      r.settled_by IS NULL OR r.settled_by = 'ai' OR p.field IS NOT NULL OR EXISTS (SELECT 1 FROM tasks t
        WHERE t.version_id = n.version_id AND t.field IN (n.field, 'whole_form') AND t.state IN ('open', 'reviewer')
          AND t.reason <> 'known') AS waiting,
      (r.value, replace(r.mark::text, 'dash_only', 'blank'))
        IS DISTINCT FROM (n.value, replace(n.mark::text, 'dash_only', 'blank')) AS wrong
    FROM sampled_numbers n JOIN form_versions v ON v.id = n.version_id JOIN forms f ON f.id = v.form_id
    JOIN seats s ON s.id = f.seat_id LEFT JOIN field_results r USING (version_id, field)
    LEFT JOIN proposed_results p USING (version_id, field) WHERE f.election_id = %(e)s),
  form AS (SELECT office, version_id, coalesce(bool_or(rejected), false) AS rejected, bool_or(replaced) AS replaced,
      bool_or(waiting) AS waiting, count(*) AS numbers, count(*) FILTER (WHERE wrong) AS wrong FROM number GROUP BY 1, 2)
  SELECT office::text, count(*) FILTER (WHERE done) AS forms_checked, count(*) FILTER (WHERE NOT done AND NOT replaced) AS forms_waiting,
    count(*) FILTER (WHERE rejected) AS forms_not_usable,
    count(*) FILTER (WHERE rejected OR (done AND wrong > 0)) AS forms_wrong,
    coalesce(sum(numbers) FILTER (WHERE done), 0)::int AS numbers_checked,
    coalesce(sum(CASE WHEN rejected THEN numbers ELSE wrong END) FILTER (WHERE done), 0)::int AS numbers_wrong
  FROM (SELECT *, rejected OR NOT waiting AS done FROM form) x GROUP BY 1 ORDER BY 1"""


def error_rate(c: Conn, election_id: str) -> list[Row]:
    """For each office: how many numbers, and how many forms, the AI got wrong in the random sample, with 95% ranges.
    Checks of close races and of the rest are never counted: they were not chosen at random. Neither is a form that is
    not finished: while `forms_waiting` is above 0 the rate is early, and may be low, because hard forms take longer.
    A form that a reviewer found unusable counts as wrong in every number."""
    rows = c.execute(SAMPLE, {"e": election_id, "rejected": settle.NOT_USABLE + "%"}).fetchall()
    for r in rows:
        r["numbers"] = _rate(r["numbers_wrong"], r["numbers_checked"], r["forms_checked"])
        r["forms"] = _rate(r["forms_wrong"], r["forms_checked"], r["forms_checked"])
    return rows


def _rate(wrong: int, checked: int, forms: int) -> Row | None:
    """The share that was wrong and its 95% range (Wilson), as shares of 1. Forms were chosen, not numbers, and mistakes
    on one form come together, so a form counts as one observation however many numbers it has. That can make the range
    wider than needed, never too narrow because of that."""
    if not checked:
        return None
    p, n, z = wrong / checked, forms, 1.96
    middle, half = (p + z * z / (2 * n)) / (1 + z * z / n), z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return {"rate": p, "low": max(0.0, middle - half) if wrong else 0.0, "high": min(1.0, middle + half)}
