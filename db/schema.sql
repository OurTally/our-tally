-- OurTally tables. No migration history before launch: change this file and rebuild the local database.

CREATE FUNCTION new_id(prefix text) RETURNS text LANGUAGE sql VOLATILE AS
$$ SELECT prefix || '_' || substr(replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', ''), 1, 20) $$;

-- Election setup, organised the way IEBC does it ------------------------------------------------------------
CREATE TYPE election_status AS ENUM ('draft', 'open', 'closed');
CREATE TYPE area_kind AS ENUM ('country', 'county', 'constituency', 'ward');
CREATE TYPE office AS ENUM ('president', 'governor', 'senator', 'woman_representative', 'mp', 'mca');

CREATE TABLE elections (
  id text PRIMARY KEY CHECK (id ~ '^[a-z0-9-]{3,60}$'),
  name text NOT NULL, held_on date NOT NULL, status election_status NOT NULL DEFAULT 'draft',
  opened_at timestamptz, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE areas (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  election_id text NOT NULL REFERENCES elections,
  kind area_kind NOT NULL, code text NOT NULL, name text NOT NULL,
  parent_id bigint, parent_kind area_kind GENERATED ALWAYS AS (CASE kind
    WHEN 'county' THEN 'country'::area_kind WHEN 'constituency' THEN 'county'::area_kind
    WHEN 'ward' THEN 'constituency'::area_kind END) STORED,
  UNIQUE (election_id, kind, code), UNIQUE (id, kind, election_id),
  FOREIGN KEY (parent_id, parent_kind, election_id) REFERENCES areas (id, kind, election_id),
  CHECK ((kind = 'country') = (parent_id IS NULL)));
CREATE INDEX ON areas (parent_id);

CREATE TABLE stations (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  election_id text NOT NULL REFERENCES elections,
  ward_id bigint NOT NULL, ward_kind area_kind NOT NULL DEFAULT 'ward' CHECK (ward_kind = 'ward'),
  code text NOT NULL CHECK (code ~ '^[0-9]{15}$'),
  centre_code text NOT NULL, centre_name text NOT NULL, stream int NOT NULL CHECK (stream > 0),
  registered_voters int NOT NULL CHECK (registered_voters >= 0),
  UNIQUE (election_id, code), UNIQUE (id, election_id),
  FOREIGN KEY (ward_id, ward_kind, election_id) REFERENCES areas (id, kind, election_id),
  CHECK (substr(code, 11, 3) = centre_code AND substr(code, 14, 2)::int = stream));
CREATE INDEX ON stations (ward_id);

-- The 15 digits name the county, constituency and ward too, so they must agree with where the station is listed.
CREATE FUNCTION station_code_fits() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM areas w JOIN areas k ON k.id = w.parent_id JOIN areas y ON y.id = k.parent_id
                 WHERE w.id = NEW.ward_id AND y.code || k.code || w.code = left(NEW.code, 10)) THEN
    RAISE EXCEPTION 'station code % does not fit its ward', NEW.code USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER station_code_fits BEFORE INSERT OR UPDATE ON stations FOR EACH ROW EXECUTE FUNCTION station_code_fits();

CREATE TABLE seats (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  election_id text NOT NULL REFERENCES elections, office office NOT NULL, area_id bigint NOT NULL,
  area_kind area_kind NOT NULL GENERATED ALWAYS AS (CASE office WHEN 'president' THEN 'country'::area_kind
    WHEN 'mp' THEN 'constituency'::area_kind WHEN 'mca' THEN 'ward'::area_kind ELSE 'county'::area_kind END) STORED,
  station_form_type text NOT NULL CHECK (station_form_type ~ '^3[4-9]A$'),
  FOREIGN KEY (area_id, area_kind, election_id) REFERENCES areas (id, kind, election_id),
  UNIQUE (election_id, office, area_id), UNIQUE (id, election_id));

CREATE TABLE candidates (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  seat_id bigint NOT NULL REFERENCES seats, ballot_order int NOT NULL CHECK (ballot_order BETWEEN 1 AND 200),
  name text NOT NULL, party text, UNIQUE (seat_id, ballot_order));

-- Changes the service account sends after an election opens wait here for an admin.
CREATE TABLE setup_changes (
  id text PRIMARY KEY DEFAULT new_id('chg'), election_id text NOT NULL REFERENCES elections,
  kind text NOT NULL, payload jsonb NOT NULL, sent_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  state text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'approved', 'refused')),
  decided_by text, reason text, decided_at timestamptz);

-- Forms -----------------------------------------------------------------------------------------------------
CREATE TYPE votes_status AS ENUM
  ('received', 'preprocessed', 'escalated', 'needs_people', 'ai_agreed', 'people_confirmed', 'under_review');
CREATE TYPE details_status AS ENUM ('waiting', 'reading', 'agreed', 'needs_people', 'done');

-- One row per paper form expected: an A form belongs to a station, a B or C form to an area.
CREATE TABLE forms (
  id text PRIMARY KEY DEFAULT new_id('frm'),
  election_id text NOT NULL REFERENCES elections, seat_id bigint NOT NULL,
  form_type text NOT NULL CHECK (form_type ~ '^3[4-9][A-D]$'),
  station_id bigint, area_id bigint,
  current_version_id text, created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (seat_id, election_id) REFERENCES seats (id, election_id),
  FOREIGN KEY (station_id, election_id) REFERENCES stations (id, election_id),
  CHECK ((right(form_type, 1) = 'A') = (station_id IS NOT NULL)), CHECK (num_nonnulls(station_id, area_id) = 1),
  UNIQUE NULLS NOT DISTINCT (seat_id, form_type, station_id, area_id));
CREATE UNIQUE INDEX one_station_form_per_seat ON forms (seat_id, station_id) WHERE station_id IS NOT NULL;
CREATE INDEX ON forms (station_id);
CREATE INDEX ON forms (area_id);

-- A form must be the right type for its seat, and its station or area must lie inside the seat's area.
CREATE FUNCTION form_fits_seat() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE seat seats; place bigint;
BEGIN
  SELECT * INTO seat FROM seats WHERE id = NEW.seat_id;
  place := coalesce(NEW.area_id, (SELECT ward_id FROM stations WHERE id = NEW.station_id));
  IF left(NEW.form_type, 2) <> left(seat.station_form_type, 2) OR NOT EXISTS (
      WITH RECURSIVE up AS (SELECT id, parent_id, election_id FROM areas WHERE id = place
        UNION ALL SELECT a.id, a.parent_id, a.election_id FROM areas a JOIN up ON a.id = up.parent_id)
      SELECT 1 FROM up WHERE id = seat.area_id AND election_id = NEW.election_id) THEN
    RAISE EXCEPTION 'form % does not belong to this seat', NEW.form_type USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER form_fits_seat BEFORE INSERT OR UPDATE OF seat_id, form_type, station_id, area_id, election_id ON forms
  FOR EACH ROW EXECUTE FUNCTION form_fits_seat();

-- Votes are stored by ballot position, so positions and names are fixed once a seat has a form.
CREATE FUNCTION candidates_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM forms WHERE seat_id IN (coalesce(NEW.seat_id, OLD.seat_id), coalesce(OLD.seat_id, NEW.seat_id))
             AND current_version_id IS NOT NULL) THEN
    RAISE EXCEPTION 'candidates are fixed once forms have arrived' USING ERRCODE = 'check_violation';
  END IF;
  RETURN coalesce(NEW, OLD);
END $$;
CREATE TRIGGER candidates_fixed BEFORE INSERT OR DELETE OR UPDATE OF seat_id, ballot_order, name ON candidates
  FOR EACH ROW EXECUTE FUNCTION candidates_fixed();

-- One row per different file published for a form. Never deleted.
CREATE TABLE form_versions (
  id text PRIMARY KEY DEFAULT new_id('ver'), form_id text REFERENCES forms,   -- empty until matched to a station
  sha256 text NOT NULL UNIQUE CHECK (sha256 ~ '^[0-9a-f]{64}$'), storage_key text NOT NULL,
  media_type text NOT NULL, bytes int NOT NULL, source_url text NOT NULL, fetched_at timestamptz NOT NULL,
  votes_status votes_status NOT NULL DEFAULT 'received', details_status details_status NOT NULL DEFAULT 'waiting',
  generation int NOT NULL DEFAULT 1,                     -- goes up when this version must be processed again
  flags text[] NOT NULL DEFAULT '{}', prep jsonb NOT NULL DEFAULT '{}', -- crop keys, gate result, OCR text
  failed_reason text, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (id, form_id));
CREATE INDEX ON form_versions (form_id);
CREATE INDEX ON form_versions (votes_status);
ALTER TABLE forms ADD FOREIGN KEY (current_version_id, id) REFERENCES form_versions (id, form_id);

CREATE TABLE sightings (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, upload_id text NOT NULL UNIQUE DEFAULT new_id('upl'),
  version_id text NOT NULL REFERENCES form_versions, source_url text NOT NULL, fetched_at timestamptz NOT NULL,
  sent_by text NOT NULL, seen_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX ON sightings (version_id);

CREATE FUNCTION original_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.sha256, NEW.storage_key, NEW.media_type, NEW.bytes, NEW.source_url, NEW.fetched_at)
     IS DISTINCT FROM (OLD.sha256, OLD.storage_key, OLD.media_type, OLD.bytes, OLD.source_url, OLD.fetched_at)
     OR NEW.generation < OLD.generation THEN RAISE EXCEPTION 'the original file record cannot change'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER original_fixed BEFORE UPDATE ON form_versions FOR EACH ROW EXECUTE FUNCTION original_fixed();

-- True when a JSON number follows the same rule as the tables: only a written mark may carry a value.
CREATE FUNCTION good_value(v jsonb) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN v->>'mark' = 'written' THEN coalesce(v->>'value' ~ '^[0-9]{1,9}$', true)
    ELSE coalesce(v->>'mark' IN ('blank', 'dash_only', 'unreadable'), false) AND v->>'value' IS NULL END $$;
CREATE FUNCTION good_values(v jsonb) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
  SELECT jsonb_typeof(v) = 'object' AND coalesce((SELECT bool_and(good_value(x.value)) FROM jsonb_each(v) x), false) $$;

-- Reading ---------------------------------------------------------------------------------------------------
CREATE TYPE mark AS ENUM ('written', 'blank', 'dash_only', 'unreadable');

CREATE TABLE readings (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text NOT NULL REFERENCES form_versions,
  pass text NOT NULL CHECK (pass IN ('ocr', 'first_pass', 'second_pass')), model text NOT NULL, provider text,
  prompt_sha text NOT NULL, images_sha text NOT NULL, raw jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (version_id, pass, model, prompt_sha, images_sha));

-- What each reading said for each field. Field names: see CONTRACT.md.
CREATE TABLE reading_values (
  reading_id bigint NOT NULL REFERENCES readings, field text NOT NULL, as_written text NOT NULL DEFAULT '',
  value int CHECK (value >= 0), mark mark NOT NULL, PRIMARY KEY (reading_id, field), CHECK (mark = 'written' OR value IS NULL));

CREATE TABLE costs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text REFERENCES form_versions, pass text NOT NULL,
  model text NOT NULL, tokens_in int NOT NULL DEFAULT 0, tokens_out int NOT NULL DEFAULT 0,
  usd numeric(12, 8) NOT NULL DEFAULT 0, billed_to text NOT NULL, ok boolean NOT NULL, at timestamptz NOT NULL DEFAULT now());

-- The accepted answer for each field of each version. This is what the public tally adds up.
CREATE TYPE settled_by AS ENUM ('ai', 'people', 'reviewer');
CREATE TABLE field_results (
  version_id text NOT NULL REFERENCES form_versions, field text NOT NULL, as_written text NOT NULL DEFAULT '',
  value int CHECK (value >= 0), mark mark NOT NULL, settled_by settled_by NOT NULL, answers_needed int, -- X used
  under_review boolean NOT NULL DEFAULT false, settled_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (version_id, field), CHECK (mark = 'written' OR value IS NULL),
  CHECK (settled_by <> 'people' OR answers_needed >= 2));

CREATE TABLE corrections (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text NOT NULL REFERENCES form_versions,
  field text NOT NULL, old jsonb NOT NULL, new jsonb NOT NULL, reason text NOT NULL, decided_by text NOT NULL,
  at timestamptz NOT NULL DEFAULT now());

-- Derived forms (B and C): every printed row, and how it compares with our own A readings ----------------------
CREATE TABLE derived_rows (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text NOT NULL REFERENCES form_versions,
  row_code text NOT NULL, station_id bigint REFERENCES stations, area_id bigint REFERENCES areas,
  cells jsonb NOT NULL CHECK (good_values(cells)),                           -- {field: {as_written, value, mark}}
  UNIQUE (version_id, row_code));
CREATE TYPE row_result AS ENUM ('matches', 'differs', 'station_form_missing', 'station_not_listed', 'not_settled_yet');
CREATE TABLE comparisons (
  version_id text NOT NULL REFERENCES form_versions, row_code text NOT NULL,
  a_version_id text REFERENCES form_versions, result row_result NOT NULL, differing text[] NOT NULL DEFAULT '{}',
  at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (version_id, row_code));

-- People ----------------------------------------------------------------------------------------------------
CREATE TABLE helpers (                                    -- a phone with a random cookie; no personal details
  id text PRIMARY KEY DEFAULT new_id('hlp'), cookie_sha text NOT NULL UNIQUE, network_sha text,
  known_right int NOT NULL DEFAULT 0, known_wrong int NOT NULL DEFAULT 0, trusted boolean NOT NULL DEFAULT false,
  suspended boolean NOT NULL DEFAULT false, push jsonb, quiet jsonb, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE helper_sessions (                            -- one visit; see app/sessions.py
  id text PRIMARY KEY DEFAULT new_id('ses'), helper_id text NOT NULL REFERENCES helpers ON DELETE CASCADE,
  network_sha text NOT NULL, wide_sha text NOT NULL, agent_sha text NOT NULL,   -- keyed hashes, see app/limits.py
  device text NOT NULL, started_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX ON helper_sessions (helper_id, last_seen_at);
CREATE INDEX ON helper_sessions (network_sha);

CREATE TYPE task_state AS ENUM ('open', 'agreed', 'reviewer', 'resolved', 'cancelled');
CREATE TABLE tasks (
  id text PRIMARY KEY DEFAULT new_id('tsk'), version_id text NOT NULL REFERENCES form_versions,
  kind text NOT NULL CHECK (kind IN ('number', 'station', 'whole_form', 'detail')), field text NOT NULL,
  reason text NOT NULL CHECK (reason IN ('doubt', 'report', 'audit', 'derived_mismatch', 'known')),
  priority int NOT NULL, answers_needed int NOT NULL CHECK (answers_needed >= 2), max_answers int NOT NULL CHECK (max_answers >= answers_needed),
  state task_state NOT NULL DEFAULT 'open', known_answer jsonb, result jsonb,
  ai_recheck jsonb,                                         -- what the AI saw when a mark came in; staff only
  shuffle double precision NOT NULL DEFAULT random(), created_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz,
  CHECK ((reason = 'known') = (known_answer IS NOT NULL)));
CREATE FUNCTION task_never_easier() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN IF NEW.answers_needed < OLD.answers_needed THEN RAISE EXCEPTION 'answers_needed never goes down on a task'; END IF; RETURN NEW; END $$;
CREATE TRIGGER task_never_easier BEFORE UPDATE OF answers_needed ON tasks FOR EACH ROW EXECUTE FUNCTION task_never_easier();
CREATE UNIQUE INDEX one_live_task_per_field ON tasks (version_id, field) WHERE state IN ('open', 'reviewer') AND reason <> 'known';
CREATE INDEX ON tasks (priority, shuffle) WHERE state = 'open';

CREATE TYPE claim_state AS ENUM ('active', 'answered', 'expired', 'skipped', 'flagged', 'not_needed');
CREATE TABLE claims (
  id text PRIMARY KEY DEFAULT new_id('clm'), task_id text NOT NULL REFERENCES tasks, helper_id text NOT NULL REFERENCES helpers,
  session_id text REFERENCES helper_sessions, state claim_state NOT NULL DEFAULT 'active', expires_at timestamptz NOT NULL,
  answer jsonb CHECK (good_values(answer)), network_sha text,
  problem text CHECK (problem IN ('wrong_row', 'bad_close_up', 'wrong_station', 'wrong_form', 'bad_photo')),
  counts boolean NOT NULL DEFAULT false,                  -- answer: {field: {as_written, value, mark}}; counts: was the helper trusted when they answered
  image_token text NOT NULL UNIQUE DEFAULT new_id('img'), created_at timestamptz NOT NULL DEFAULT now(), answered_at timestamptz,
  UNIQUE (task_id, helper_id), CHECK ((state = 'flagged') = (problem IS NOT NULL)));
CREATE UNIQUE INDEX one_active_claim_per_helper ON claims (helper_id) WHERE state = 'active';

CREATE TABLE reports (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, version_id text NOT NULL REFERENCES form_versions,
  problem text NOT NULL CHECK (problem IN ('wrong_number', 'wrong_station', 'wrong_form', 'bad_photo', 'other')),
  field text NOT NULL,                                    -- 'station' or 'whole_form' when it is not one number
  note text NOT NULL DEFAULT '' CHECK (length(note) <= 500), reporter_sha text NOT NULL, task_id text REFERENCES tasks,
  at timestamptz NOT NULL DEFAULT now(), UNIQUE (version_id, problem, field, reporter_sha));

-- Staff, the scraper account, settings -------------------------------------------------------------------------
CREATE TABLE staff (id text PRIMARY KEY DEFAULT new_id('stf'), handle text NOT NULL UNIQUE,
  role text NOT NULL CHECK (role IN ('reviewer', 'admin')), suspended boolean NOT NULL DEFAULT false,
  passkeys jsonb NOT NULL DEFAULT '[]', invite_sha text UNIQUE, invite_expires timestamptz);
CREATE TABLE staff_sessions (id text PRIMARY KEY DEFAULT new_id('ses'), token_sha text NOT NULL UNIQUE,
  staff_id text NOT NULL REFERENCES staff, network_sha text NOT NULL, device text NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now(), last_seen_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL, ended_at timestamptz);
CREATE TABLE review_cases (
  task_id text NOT NULL REFERENCES tasks, staff_id text NOT NULL REFERENCES staff, claimed_at timestamptz NOT NULL DEFAULT now(),
  decision jsonb, reason text, decided_at timestamptz, PRIMARY KEY (task_id, staff_id));
CREATE TABLE service_accounts (client_id text PRIMARY KEY, name text NOT NULL, secret_hash text NOT NULL,
  scopes text[] NOT NULL, active boolean NOT NULL DEFAULT true, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE service_tokens (token_sha text PRIMARY KEY, client_id text NOT NULL REFERENCES service_accounts,
  scopes text[] NOT NULL, expires_at timestamptz NOT NULL);
CREATE TABLE settings (key text PRIMARY KEY, value jsonb NOT NULL, changed_at timestamptz NOT NULL DEFAULT now());
INSERT INTO settings (key, value) VALUES
  ('answers_needed', '{"normal": 3, "close_or_disputed": 5}'), ('max_answers', '9'),
  ('model_calls_on', 'true'), ('uploads_on', 'true'), ('invitations_on', 'false'), ('new_helper_known_items', '5'), ('flags_needed', '2'),
  ('reviewers_needed', '{"normal": 1, "close_or_disputed": 2}');
CREATE TABLE rate_limits (action text NOT NULL, who text NOT NULL, until timestamptz NOT NULL, tries int NOT NULL DEFAULT 1,
  PRIMARY KEY (action, who, until));
CREATE INDEX ON rate_limits (until);
CREATE TABLE idempotency (key_sha text PRIMARY KEY, request_sha text NOT NULL, status int NOT NULL, body jsonb,
  at timestamptz NOT NULL DEFAULT now());

-- Public change log: insert only, each row carries the hash of the row before it -------------------------------
CREATE TABLE audit_log (seq bigint PRIMARY KEY, at timestamptz NOT NULL, actor text NOT NULL, action text NOT NULL,
  detail jsonb NOT NULL, prev_hash text NOT NULL, hash text NOT NULL);
CREATE FUNCTION audit_chain() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE last audit_log;
BEGIN
  PERFORM pg_advisory_xact_lock(7001);
  SELECT * INTO last FROM audit_log ORDER BY seq DESC LIMIT 1;
  NEW.seq := coalesce(last.seq, 0) + 1; NEW.at := clock_timestamp(); NEW.prev_hash := coalesce(last.hash, repeat('0', 64));
  NEW.hash := encode(sha256(convert_to(NEW.seq || '|' || to_char(NEW.at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
    || '|' || NEW.actor || '|' || NEW.action || '|' || NEW.detail::text || '|' || NEW.prev_hash, 'UTF8')), 'hex');
  RETURN NEW;
END $$;
CREATE TRIGGER audit_chain BEFORE INSERT ON audit_log FOR EACH ROW EXECUTE FUNCTION audit_chain();
CREATE FUNCTION never_change() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION '% is insert only', TG_TABLE_NAME; END $$;
CREATE TRIGGER audit_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log FOR EACH STATEMENT EXECUTE FUNCTION never_change();
CREATE TRIGGER readings_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON readings FOR EACH STATEMENT EXECUTE FUNCTION never_change();
CREATE TRIGGER versions_kept BEFORE DELETE OR TRUNCATE ON form_versions FOR EACH STATEMENT EXECUTE FUNCTION never_change();
CREATE TRIGGER reading_values_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON reading_values FOR EACH STATEMENT EXECUTE FUNCTION never_change();
CREATE TRIGGER sightings_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON sightings FOR EACH STATEMENT EXECUTE FUNCTION never_change();
CREATE TRIGGER corrections_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON corrections FOR EACH STATEMENT EXECUTE FUNCTION never_change();
