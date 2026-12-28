-- Reading ---------------------------------------------------------------------------------------------------
CREATE TYPE mark AS ENUM ('written', 'blank', 'dash_only', 'unreadable');

CREATE TABLE readings (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text NOT NULL REFERENCES form_versions,
  pass text NOT NULL CHECK (pass IN ('ocr', 'first_pass', 'second_pass', 'remarks')), model text NOT NULL, provider text,
  generation int NOT NULL,                               -- the version's generation when it was read
  prompt_sha text NOT NULL, images_sha text NOT NULL, raw jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (version_id, generation, pass, model, prompt_sha, images_sha));

-- What each reading said for each field. Field names: see CONTRACT.md.
CREATE TABLE reading_values (
  reading_id bigint NOT NULL REFERENCES readings, field text NOT NULL, as_written text NOT NULL DEFAULT '',
  value int CHECK (value >= 0), mark mark NOT NULL, PRIMARY KEY (reading_id, field), CHECK (mark = 'written' OR value IS NULL));

CREATE TABLE costs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text REFERENCES form_versions, pass text NOT NULL,
  model text NOT NULL, tokens_in int NOT NULL DEFAULT 0, tokens_out int NOT NULL DEFAULT 0,
  usd numeric(12, 8) NOT NULL DEFAULT 0, billed_to text NOT NULL, ok boolean NOT NULL, at timestamptz NOT NULL DEFAULT now());

-- The accepted answer for each field of each version. This is what the public tally adds up.
CREATE FUNCTION has_number(field text, value int, mark mark) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
  SELECT mark <> 'written' OR value IS NOT NULL OR field IN ('station', 'serial_number') OR starts_with(field, 'detail_') $$;
CREATE TYPE settled_by AS ENUM ('ai', 'people', 'reviewer', 'iebc');  -- iebc: from its B form, app/settling/filling.py
CREATE TABLE field_results (
  version_id text NOT NULL REFERENCES form_versions, field text NOT NULL, as_written text NOT NULL DEFAULT '',
  value int CHECK (value >= 0), mark mark NOT NULL, settled_by settled_by NOT NULL, answers_needed int, -- X used
  under_review boolean NOT NULL DEFAULT false, settled_at timestamptz NOT NULL DEFAULT now(),
  reading_ids bigint[], task_id text,                    -- the evidence: two agreeing readings, or the task that was decided,
  from_version text REFERENCES form_versions,            -- or IEBC's B form that has the number
  PRIMARY KEY (version_id, field), CHECK (mark = 'written' OR value IS NULL), CHECK (has_number(field, value, mark)),
  CHECK (settled_by <> 'people' OR coalesce(answers_needed, 0) >= 1),
  CHECK (CASE settled_by WHEN 'ai' THEN coalesce(cardinality(reading_ids), 0) = 2 WHEN 'iebc' THEN from_version IS NOT NULL ELSE task_id IS NOT NULL END));

-- Decisions about a counted form that are not counted yet, because the numbers they lead to are still being checked.
-- They replace the counted numbers together, in one step, or not at all.
CREATE TABLE proposed_results (
  version_id text NOT NULL REFERENCES form_versions, field text NOT NULL, as_written text NOT NULL DEFAULT '',
  value int CHECK (value >= 0), mark mark NOT NULL, settled_by settled_by NOT NULL CHECK (settled_by <> 'ai'),
  answers_needed int, task_id text NOT NULL, reason text NOT NULL, at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (version_id, field), CHECK (mark = 'written' OR value IS NULL), CHECK (has_number(field, value, mark)),
  CHECK (settled_by <> 'people' OR coalesce(answers_needed, 0) >= 1));

CREATE TABLE corrections (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text NOT NULL REFERENCES form_versions,
  field text NOT NULL, old jsonb NOT NULL, new jsonb NOT NULL, reason text NOT NULL, decided_by text NOT NULL,
  task_id text, at timestamptz NOT NULL DEFAULT now());
CREATE INDEX ON corrections (version_id, field, at DESC);

-- Derived forms (B and C): every printed row, and how it compares with our own A readings ----------------------
CREATE TABLE derived_rows (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text NOT NULL REFERENCES form_versions,
  row_code text NOT NULL, station_id bigint REFERENCES stations, area_id bigint REFERENCES areas,
  cells jsonb NOT NULL CHECK (good_values(cells)),                           -- {field: {as_written, value, mark}}
  UNIQUE (version_id, row_code));
CREATE TYPE row_result AS ENUM ('matches', 'differs', 'station_form_missing', 'station_not_listed', 'not_settled_yet', 'filled_in');
CREATE TABLE comparisons (
  version_id text NOT NULL REFERENCES form_versions, row_code text NOT NULL,
  a_version_id text REFERENCES form_versions, result row_result NOT NULL, differing text[] NOT NULL DEFAULT '{}',
  at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (version_id, row_code));
CREATE INDEX ON comparisons (a_version_id);
