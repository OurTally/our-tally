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
CREATE INDEX ON forms (current_version_id);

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

-- Votes are stored by ballot position, so positions and names are fixed once any file was linked to a form of the seat,
-- even if that file was later replaced or rejected. Until the seat opens nobody reads its forms, and one of them is
-- needed to check the order, so before that only a number that someone read or typed fixes the list.
CREATE FUNCTION candidates_are_fixed(seats bigint[]) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
  RETURN EXISTS (SELECT 1 FROM forms f JOIN seats s ON s.id = f.seat_id JOIN form_versions v ON v.form_id = f.id
    WHERE f.seat_id = ANY(seats) AND (s.opened_at IS NOT NULL OR EXISTS (SELECT 1 FROM readings WHERE version_id = v.id)
      OR EXISTS (SELECT 1 FROM field_results WHERE version_id = v.id)
      OR EXISTS (SELECT 1 FROM tasks t WHERE t.version_id = v.id AND t.kind IN ('number', 'whole_form')
        AND (EXISTS (SELECT 1 FROM claims WHERE task_id = t.id AND answer IS NOT NULL)
          OR EXISTS (SELECT 1 FROM review_cases WHERE task_id = t.id AND decision IS NOT NULL)))));
END $$;
-- Both sides lock the seat, so neither can slip past the other.
CREATE FUNCTION candidates_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE changed bigint[] := ARRAY[coalesce(NEW.seat_id, OLD.seat_id), coalesce(OLD.seat_id, NEW.seat_id)];
BEGIN
  PERFORM 1 FROM seats WHERE id = ANY(changed) ORDER BY id FOR NO KEY UPDATE;
  IF candidates_are_fixed(changed) THEN
    RAISE EXCEPTION 'candidates are fixed once forms have arrived' USING ERRCODE = 'check_violation';
  END IF;
  RETURN coalesce(NEW, OLD);
END $$;
-- The app may delete a candidate, but only one too many on a seat that is not open yet.
CREATE FUNCTION candidates_stay() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM 1 FROM seats WHERE id = OLD.seat_id AND opened_at IS NULL FOR NO KEY UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'candidates can only be removed before the seat opens' USING ERRCODE = 'check_violation';
  END IF;
  RETURN OLD;
END $$;
CREATE TRIGGER candidates_stay BEFORE DELETE ON candidates FOR EACH ROW EXECUTE FUNCTION candidates_stay();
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
  over_approved jsonb,                                   -- the exact figures over the register that a reviewer approved
  failed_reason text, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (id, form_id));
CREATE FUNCTION lock_seat() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN PERFORM 1 FROM seats WHERE id = (SELECT seat_id FROM forms WHERE id = NEW.form_id) FOR SHARE; RETURN NEW; END $$;
CREATE TRIGGER lock_seat BEFORE INSERT OR UPDATE OF form_id ON form_versions FOR EACH ROW EXECUTE FUNCTION lock_seat();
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
