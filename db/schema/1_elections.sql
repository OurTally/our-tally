-- OurTally tables. No migration history before launch: change these files and rebuild the local database.
-- app/setup.py loads every file in this folder, in the order of their names. Put a new table where it belongs:
-- 1 areas, stations, seats, candidates. 2 forms and their files. 3 readings, results, B forms. 4 volunteers, tasks, answers.
-- 5 staff, accounts, leaderboard, sampling, settings, limits. 6 the public log. 7 rules across tables. 8 the addresses of public pages, which fills in every `slug`.
-- 9 opening a seat.

CREATE FUNCTION new_id(prefix text) RETURNS text LANGUAGE sql VOLATILE AS
$$ SELECT prefix || '_' || substr(replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', ''), 1, 20) $$;

-- Election setup, organised the way IEBC does it ------------------------------------------------------------
CREATE TYPE election_status AS ENUM ('draft', 'open', 'closed');
CREATE TYPE area_kind AS ENUM ('country', 'county', 'constituency', 'ward');
CREATE TYPE office AS ENUM ('president', 'governor', 'senator', 'woman_representative', 'mp', 'mca');

CREATE TABLE elections (
  id text PRIMARY KEY CHECK (id ~ '^[a-z0-9-]{3,60}$'),
  name text NOT NULL, held_on date NOT NULL, status election_status NOT NULL DEFAULT 'draft',
  opened_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(),
  slug text UNIQUE); -- in the address of its pages, from the day it opens

CREATE TABLE areas (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  election_id text NOT NULL REFERENCES elections,
  kind area_kind NOT NULL, code text NOT NULL, name text NOT NULL,
  parent_id bigint, parent_kind area_kind GENERATED ALWAYS AS (CASE kind
    WHEN 'county' THEN 'country'::area_kind WHEN 'constituency' THEN 'county'::area_kind
    WHEN 'ward' THEN 'constituency'::area_kind END) STORED,
  slug text, UNIQUE (parent_id, slug),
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
  slug text, UNIQUE (ward_id, slug, stream), -- the same for all streams of a centre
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
  opened_at timestamptz,                                 -- empty: its forms wait unread, and the public does not see it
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
