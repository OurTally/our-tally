-- People ----------------------------------------------------------------------------------------------------
CREATE TABLE helpers (                                    -- a phone with a random cookie; no personal details
  id text PRIMARY KEY DEFAULT new_id('hlp'), cookie_sha text NOT NULL UNIQUE, network_sha text,
  known_right int NOT NULL DEFAULT 0, known_wrong int NOT NULL DEFAULT 0, trusted boolean NOT NULL DEFAULT false,
  suspended boolean NOT NULL DEFAULT false, push jsonb, quiet jsonb, created_at timestamptz NOT NULL DEFAULT now(),
  recheck_due boolean NOT NULL DEFAULT false,             -- no longer trusted: ask again what they settled, see app/suspend.py
  reset_due boolean NOT NULL DEFAULT false, reset_at timestamptz);  -- progress starts again at the next request, see app/leaderboard.py
CREATE INDEX ON helpers (id) WHERE recheck_due;

CREATE TABLE helper_sessions (                            -- one visit; see app/sessions.py
  id text PRIMARY KEY DEFAULT new_id('ses'), helper_id text NOT NULL REFERENCES helpers ON DELETE CASCADE,
  network_sha text NOT NULL, wide_sha text NOT NULL, agent_sha text NOT NULL,   -- keyed hashes, see app/limits.py
  device text NOT NULL, started_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX ON helper_sessions (helper_id, last_seen_at);
CREATE INDEX ON helper_sessions (network_sha);

CREATE TABLE invitations (helper_id text NOT NULL REFERENCES helpers ON DELETE CASCADE, sent_at timestamptz NOT NULL,
  PRIMARY KEY (helper_id, sent_at));

CREATE TYPE task_state AS ENUM ('open', 'agreed', 'reviewer', 'resolved', 'cancelled');
CREATE TABLE tasks (
  id text PRIMARY KEY DEFAULT new_id('tsk'), version_id text NOT NULL REFERENCES form_versions,
  kind text NOT NULL CHECK (kind IN ('number', 'station', 'whole_form', 'detail')), field text NOT NULL,
  reason text NOT NULL CHECK (reason IN ('doubt', 'report', 'audit', 'derived_mismatch', 'known')),
  priority int NOT NULL, answers_needed int NOT NULL CHECK (answers_needed >= 1), max_answers int NOT NULL CHECK (max_answers >= answers_needed),
  state task_state NOT NULL DEFAULT 'open', known_answer jsonb,
  result jsonb CHECK (result IS NULL OR good_values(result)),
  disputed boolean NOT NULL DEFAULT false,                  -- a mark or a B form is behind it: needs the higher X and more reviewers
  ai_look text CHECK (ai_look IN ('waiting', 'done', 'gave_up')), -- a mark waits for the AI's second look; empty: none needed
  printed jsonb NOT NULL DEFAULT '[]',                      -- figures on B forms that differ from ours: [{value, mark}]
  ai_recheck jsonb,                                         -- what the AI saw when a mark came in; staff only
  shuffle double precision NOT NULL DEFAULT random(), created_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz,
  CHECK ((reason = 'known') = (known_answer IS NOT NULL)));
CREATE FUNCTION task_never_easier() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN IF NEW.answers_needed < OLD.answers_needed THEN RAISE EXCEPTION 'answers_needed never goes down on a task'; END IF; RETURN NEW; END $$;
CREATE TRIGGER task_never_easier BEFORE UPDATE OF answers_needed ON tasks FOR EACH ROW EXECUTE FUNCTION task_never_easier();
CREATE UNIQUE INDEX one_live_task_per_field ON tasks (version_id, field) WHERE state IN ('open', 'reviewer') AND reason <> 'known';
-- Volunteers do not know station codes, so a question about one goes to a reviewer, whatever opened it.
CREATE FUNCTION station_to_reviewer() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN NEW.state := 'reviewer'; RETURN NEW; END $$;
CREATE TRIGGER station_to_reviewer BEFORE INSERT ON tasks FOR EACH ROW WHEN (NEW.kind = 'station' AND NEW.state = 'open')
  EXECUTE FUNCTION station_to_reviewer();
CREATE INDEX ON tasks (priority, shuffle) WHERE state = 'open';
CREATE INDEX ON tasks (version_id, field, state);
ALTER TABLE field_results ADD FOREIGN KEY (task_id) REFERENCES tasks;
ALTER TABLE proposed_results ADD FOREIGN KEY (task_id) REFERENCES tasks;
ALTER TABLE corrections ADD FOREIGN KEY (task_id) REFERENCES tasks;

-- A result must be what its evidence says, whatever the application does.
CREATE FUNCTION evidence_fits() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE fits boolean;
BEGIN
  IF NEW.settled_by = 'ai' THEN
    -- The same rule as agreeing_readings in app/settling/readings.py: two models that saw the same picture, or one of them both;
    -- never two of the second pass; and one of the second pass if the page could not be straightened (no gate).
    SELECT count(*) = 2 AND count(DISTINCT r.model) = 2 AND count(*) FILTER (WHERE r.pass = 'second_pass') < 2
        AND (count(DISTINCT r.raw->>'picture') = 1 OR bool_or(r.raw->>'picture' = 'both'))
        AND (bool_or(r.pass = 'second_pass') OR bool_and(v.prep->'gate' = 'true')) INTO fits FROM readings r
      JOIN form_versions v ON v.id = r.version_id AND v.generation = r.generation
      JOIN reading_values x ON x.reading_id = r.id AND x.field = NEW.field
        AND (x.mark = NEW.mark OR (x.mark IN ('blank', 'dash_only') AND NEW.mark IN ('blank', 'dash_only')))  -- both: no number
        AND x.value IS NOT DISTINCT FROM NEW.value AND (x.value IS NOT NULL OR x.as_written = NEW.as_written OR x.mark <> 'written')
      WHERE r.id = ANY(NEW.reading_ids) AND r.version_id = NEW.version_id
        AND r.pass IN ('first_pass', 'second_pass') AND NOT r.raw ? 'unusable'
        AND r.raw->>'picture' IN ('prepared', 'original', 'normalized', 'both');  -- 'marked', the look after a report, is no evidence
  ELSIF NEW.settled_by = 'iebc' THEN
    -- The row of this polling station on the current B form of the same seat, with nothing on that form that does not add up.
    SELECT count(*) = 1 AND bool_and(NEW.mark = 'written' AND NEW.value = CASE x.cell->>'mark' WHEN 'dash_only' THEN 0 ELSE (x.cell->>'value')::int END)
      INTO fits FROM form_versions v JOIN forms f ON f.id = v.form_id JOIN derived_rows d ON d.station_id = f.station_id AND d.version_id = NEW.from_version
      JOIN form_versions b ON b.id = d.version_id AND NOT b.flags && ARRAY['row_sums_differ', 'column_totals_differ', 'column_totals_missing', 'row_repeated']
      JOIN forms bf ON bf.current_version_id = b.id AND bf.seat_id = f.seat_id
      CROSS JOIN LATERAL (SELECT d.cells->(CASE NEW.field WHEN 'total' THEN 'valid' ELSE NEW.field END) AS cell) x WHERE v.id = NEW.version_id;
  ELSE
    SELECT t.reason <> 'known' AND t.result->NEW.field->>'mark' = NEW.mark::text
        AND t.result->NEW.field->>'as_written' = NEW.as_written AND (t.result->NEW.field->>'value')::int IS NOT DISTINCT FROM NEW.value
        AND (NEW.settled_by <> 'people' OR NEW.answers_needed = t.answers_needed)
        AND t.state = CASE NEW.settled_by WHEN 'people' THEN 'agreed' ELSE 'resolved' END::task_state
      INTO fits FROM tasks t WHERE t.id = NEW.task_id AND t.version_id = NEW.version_id;
  END IF;
  IF fits IS NOT TRUE THEN
    RAISE EXCEPTION 'the evidence for % of % does not support this result', NEW.field, NEW.version_id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER evidence_fits BEFORE INSERT OR UPDATE OF version_id, field, as_written, value, mark, settled_by, answers_needed, reading_ids, task_id, from_version
  ON field_results FOR EACH ROW EXECUTE FUNCTION evidence_fits();

CREATE TYPE claim_state AS ENUM ('active', 'answered', 'expired', 'skipped', 'flagged', 'not_needed');
CREATE TABLE claims (
  id text PRIMARY KEY DEFAULT new_id('clm'), task_id text NOT NULL REFERENCES tasks, helper_id text NOT NULL REFERENCES helpers,
  session_id text REFERENCES helper_sessions, state claim_state NOT NULL DEFAULT 'active', expires_at timestamptz NOT NULL,
  answer jsonb CHECK (answer IS NULL OR good_values(answer)), network_sha text,
  problem text CHECK (problem IN ('wrong_row', 'bad_close_up', 'wrong_station', 'wrong_form', 'bad_photo')),
  counts boolean NOT NULL DEFAULT false,                  -- answer: {field: {as_written, value, mark}}; counts: was the helper trusted when they answered
  image_token text NOT NULL UNIQUE DEFAULT new_id('img'), created_at timestamptz NOT NULL DEFAULT now(), answered_at timestamptz,
  UNIQUE (task_id, helper_id), CHECK ((state = 'flagged') = (problem IS NOT NULL)));
CREATE UNIQUE INDEX one_active_claim_per_helper ON claims (helper_id) WHERE state = 'active';
CREATE INDEX ON claims (helper_id, answered_at DESC);
CREATE INDEX ON claims (session_id, state);
-- The answers that count towards X: the first from each network, and of those the first from each browser on nearby
-- networks. Cookies and browser names are free to invent. One place too few only means that one more person is asked.
CREATE VIEW counted_answers AS SELECT DISTINCT ON (k.task_id, coalesce(s.wide_sha, k.id), coalesce(s.agent_sha, k.id))
    k.id, k.task_id, k.network_sha, k.answer, k.answered_at
  FROM (SELECT DISTINCT ON (a.task_id, a.network_sha) a.* FROM claims a JOIN helpers h ON h.id = a.helper_id AND NOT h.suspended
    WHERE a.counts AND a.state = 'answered' AND a.network_sha IS NOT NULL
    ORDER BY a.task_id, a.network_sha, a.answered_at, a.id) k LEFT JOIN helper_sessions s ON s.id = k.session_id
  ORDER BY k.task_id, coalesce(s.wide_sha, k.id), coalesce(s.agent_sha, k.id), k.answered_at, k.id;

CREATE TABLE reports (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text NOT NULL REFERENCES form_versions,
  problem text NOT NULL CHECK (problem IN ('wrong_number', 'wrong_station', 'wrong_form', 'bad_photo', 'other')),
  field text NOT NULL,                                    -- 'station' or 'whole_form' when it is not one number
  note text NOT NULL DEFAULT '' CHECK (length(note) <= 500), reporter_sha text NOT NULL, task_id text REFERENCES tasks,
  network_sha text NOT NULL,                              -- keyed hash, see app/limits.py: marks count once per network
  at timestamptz NOT NULL DEFAULT now(), UNIQUE (version_id, problem, field, reporter_sha));
CREATE INDEX ON reports (task_id);
