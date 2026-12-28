"""Known items: numbers we can prove, mixed into helpers' work to see who types carefully.

Proof is never that AI models agreed. Either the same number is printed on the B form that IEBC filled in from this
station form, or a reviewer decided it, or two staff read it on the paper (app/checked_numbers.py). An item is retired when its
form is replaced, marked as wrong or in doubt, or when the number or its proof changes. A spot check (`audit`) of a number
changes nothing until a trusted answer to it differs: in a small election every number has one. It goes on beside the item, and
answers to the item never count for it. Items are never mentioned in the public log.
Run `python -m app.known` every hour."""
import argparse

from app.db import Conn, pool, tx

BLANKS = 0.05  # at most this share of new items are blank boxes

# `printed` are the cells of current B forms on rows that match our form. They are collected first: looking up the proof of
# each number on its own does not finish for the whole country.
PROVEN = """WITH printed AS MATERIALIZED (
    SELECT DISTINCT x.a_version_id AS version_id, k.key AS field, k.value->>'mark' AS mark, (k.value->>'value')::int AS value
    FROM forms b JOIN comparisons x ON x.version_id = b.current_version_id AND x.result = 'matches'
    JOIN derived_rows d USING (version_id, row_code) CROSS JOIN LATERAL jsonb_each(d.cells) k)
  SELECT v.id AS version_id, r.field, jsonb_build_object(r.field, jsonb_build_object(
      'as_written', r.as_written, 'value', r.value, 'mark', r.mark)) AS answer, r.settled_by = 'ai' AS easy,
    CASE WHEN r.mark = 'blank' THEN 'blank' WHEN r.value = 0 THEN 'zero' ELSE length(r.value::text)::text END AS size
  FROM forms f JOIN form_versions v ON v.id = f.current_version_id JOIN field_results r ON r.version_id = v.id
  LEFT JOIN printed p ON (p.version_id, p.field, p.mark) = (r.version_id, r.field, r.mark::text)
    AND coalesce(p.value, -1) = coalesce(r.value, -1)
  WHERE f.station_id IS NOT NULL AND v.votes_status IN ('ai_agreed', 'people_confirmed') AND NOT r.under_review
    AND r.mark IN ('written', 'blank') AND r.field <> 'station'
    AND (v.prep->>'gate')::boolean AND v.prep->'crops' ? r.field           -- a clear page and a close-up
    AND NOT EXISTS (SELECT 1 FROM reports p WHERE p.version_id = v.id)
    AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.version_id = v.id AND t.state IN ('open', 'reviewer') AND t.reason <> 'known'
      AND NOT (t.reason = 'audit' AND t.kind = 'number' AND t.state = 'open' AND NOT t.disputed AND NOT EXISTS (
        SELECT 1 FROM claims k JOIN field_results x ON (x.version_id, x.field) = (t.version_id, t.field) WHERE k.task_id = t.id
          AND k.counts AND (k.state = 'flagged' OR k.answer->t.field->>'value' IS DISTINCT FROM x.value::text))))
    AND (r.settled_by = 'reviewer' OR p.field IS NOT NULL)
    AND NOT EXISTS (SELECT 1 FROM checked_numbers k WHERE k.version_id = v.id AND k.field = r.field)
  UNION ALL  -- read by two staff, on a form that may not be settled. A settled number that differs from theirs ends it
  SELECT v.id, k.field, jsonb_build_object(k.field, jsonb_build_object(
      'as_written', coalesce(k.value::text, ''), 'value', k.value, 'mark', k.mark)), r.settled_by IS NOT DISTINCT FROM 'ai',
    CASE WHEN k.mark = 'blank' THEN 'blank' WHEN k.value = 0 THEN 'zero' ELSE length(k.value::text)::text END
  FROM checked_numbers k JOIN form_versions v ON v.id = k.version_id JOIN forms f ON f.current_version_id = v.id
  LEFT JOIN field_results r ON r.version_id = v.id AND r.field = k.field
  WHERE (r.field IS NULL OR (r.mark = k.mark AND r.value IS NOT DISTINCT FROM k.value AND NOT r.under_review))
    AND (v.prep->>'gate')::boolean AND v.prep->'crops' ? k.field
    AND NOT EXISTS (SELECT 1 FROM reports p WHERE p.version_id = v.id)
    AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.version_id = v.id AND t.state IN ('open', 'reviewer') AND t.reason <> 'known'
      AND t.field IN (k.field, 'whole_form'))"""


def make_known_items(c: Conn, limit: int) -> tuple[int, int]:
    """Retire items that are no longer proven, then add new ones until `limit` are open. Returns (retired, added)."""
    c.execute("SELECT pg_advisory_xact_lock(7003)")
    # One statement, so that the proofs are worked out once. Its parts all see the tasks as they were before it.
    # Take turns between sizes, then between fields, and prefer numbers nobody found hard to read.
    done = c.execute(
        f"""WITH proven AS MATERIALIZED ({PROVEN}),
            retired AS (UPDATE tasks t SET state = 'cancelled', closed_at = now() WHERE reason = 'known' AND state = 'open'
              AND NOT EXISTS (SELECT 1 FROM proven p WHERE p.version_id = t.version_id AND p.field = t.field
                AND p.answer->p.field->'value' = t.known_answer->t.field->'value'
                AND p.answer->p.field->'mark' = t.known_answer->t.field->'mark') RETURNING 1),
            wanted AS (SELECT greatest(0, %(limit)s + (SELECT count(*) FROM retired)
              - (SELECT count(*) FROM tasks WHERE reason = 'known' AND state = 'open')) AS n),
            fresh AS (SELECT p.*, row_number() OVER (PARTITION BY size, field ORDER BY easy DESC, random()) AS turn
              FROM proven p WHERE NOT EXISTS (SELECT 1 FROM tasks t WHERE t.version_id = p.version_id
                AND t.field = p.field AND t.reason = 'known')),
            mixed AS (SELECT *, row_number() OVER (PARTITION BY size ORDER BY turn, random()) AS place FROM fresh),
            added AS (INSERT INTO tasks (version_id, kind, field, reason, priority, answers_needed, max_answers, known_answer)
              SELECT version_id, 'number', field, 'known', 1, 2, 2, answer FROM mixed
              WHERE size <> 'blank' OR place <= ceil((SELECT n FROM wanted) * %(blanks)s::float)
              ORDER BY place, random() LIMIT (SELECT n FROM wanted) RETURNING 1)
            SELECT (SELECT count(*) FROM retired) AS retired, (SELECT count(*) FROM added) AS added""",
        {"limit": limit, "blanks": BLANKS}).fetchone()
    assert done
    return done["retired"], done["added"]


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.known", description=__doc__)
    parser.add_argument("--limit", type=int, default=1000, help="how many items to keep open")
    limit = parser.parse_args().limit
    with tx() as c:
        retired, added = make_known_items(c, limit)
    pool.close()
    print(f"known items: {added} added, {retired} retired")


if __name__ == "__main__":
    main()
