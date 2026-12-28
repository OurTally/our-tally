-- Staff, the scraper account, settings -------------------------------------------------------------------------
CREATE TABLE staff (id text PRIMARY KEY DEFAULT new_id('stf'), handle text NOT NULL UNIQUE,
  role text NOT NULL CHECK (role IN ('reviewer', 'admin')), suspended boolean NOT NULL DEFAULT false,
  passkeys jsonb NOT NULL DEFAULT '[]', invite_sha text UNIQUE, invite_expires timestamptz,
  seen_as text[] NOT NULL DEFAULT '{}');                    -- the volunteers whose browser they used, see app/own_work.py
CREATE TABLE staff_sessions (id text PRIMARY KEY DEFAULT new_id('ses'), token_sha text NOT NULL UNIQUE,
  staff_id text NOT NULL REFERENCES staff, network_sha text NOT NULL, device text NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now(), last_seen_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL, ended_at timestamptz);
CREATE TABLE review_cases (
  task_id text NOT NULL REFERENCES tasks, staff_id text NOT NULL REFERENCES staff, claimed_at timestamptz NOT NULL DEFAULT now(),
  decision jsonb, reason text, decided_at timestamptz, PRIMARY KEY (task_id, staff_id));
CREATE TABLE checked_numbers (                            -- two people read the paper: proof for test numbers, see app/checked_numbers.py
  version_id text NOT NULL REFERENCES form_versions, field text NOT NULL, value int CHECK (value >= 0),
  mark mark NOT NULL CHECK (mark IN ('written', 'blank')), checked_by text NOT NULL REFERENCES staff,
  also_checked_by text NOT NULL REFERENCES staff CHECK (also_checked_by <> checked_by), at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (version_id, field), CHECK ((mark = 'written') = (value IS NOT NULL)));
CREATE TABLE service_accounts (client_id text PRIMARY KEY, name text NOT NULL, secret_hash text NOT NULL,
  scopes text[] NOT NULL, active boolean NOT NULL DEFAULT true, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE service_tokens (token_sha text PRIMARY KEY, client_id text NOT NULL REFERENCES service_accounts,
  scopes text[] NOT NULL, expires_at timestamptz NOT NULL);
-- Volunteer leaderboard, see app/leaderboard.py. A row exists only while someone chose to be on it.
CREATE TABLE leaderboard_names (
  id text PRIMARY KEY DEFAULT new_id('nam'), helper_id text NOT NULL UNIQUE REFERENCES helpers ON DELETE CASCADE,
  name text NOT NULL, name_key text NOT NULL UNIQUE,      -- the key is the same for names that look the same
  answers int NOT NULL DEFAULT 0, shown boolean NOT NULL DEFAULT true);   -- both change only when the board is counted
CREATE TABLE leaderboard (                                -- one row: when it was counted, and everyone's answers together
  id int PRIMARY KEY DEFAULT 1 CHECK (id = 1), counted_to timestamptz NOT NULL DEFAULT '-infinity', checked_on date,
  week int NOT NULL DEFAULT 0, all_time int NOT NULL DEFAULT 0);
INSERT INTO leaderboard DEFAULT VALUES;
CREATE TABLE leaderboard_reports (name_id text NOT NULL REFERENCES leaderboard_names ON DELETE CASCADE,
  network_sha text NOT NULL, at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (name_id, network_sha));
CREATE TABLE leaderboard_strikes (                        -- names staff took off. Nobody can use one again, unless it is undone
  id text PRIMARY KEY, helper_id text REFERENCES helpers ON DELETE SET NULL, name text NOT NULL, name_key text NOT NULL,
  reason text NOT NULL CHECK (reason IN ('abusive', 'real_person', 'campaigning', 'advert', 'other')), reset boolean NOT NULL,
  told boolean NOT NULL DEFAULT false, struck_by text NOT NULL REFERENCES staff, at timestamptz NOT NULL DEFAULT now(),
  undone_by text REFERENCES staff, undone_at timestamptz);
CREATE INDEX ON leaderboard_strikes (helper_id);
CREATE INDEX ON leaderboard_strikes (name_key);

-- Checking what the AI agreed on, see app/sampling.py. The seed is secret until the election is closed; its hash is in
-- the public log from the start. `forms` is the size of the random sample for each office, fixed with the seed.
CREATE TABLE sampling (
  election_id text PRIMARY KEY REFERENCES elections, seed text NOT NULL, forms int NOT NULL CHECK (forms >= 0),
  at timestamptz NOT NULL DEFAULT now(), revealed_at timestamptz);
CREATE TABLE sampled_numbers (                            -- what the AI had settled on the forms of the random sample
  version_id text NOT NULL REFERENCES form_versions, field text NOT NULL, value int, mark mark NOT NULL,
  PRIMARY KEY (version_id, field));

CREATE TABLE shared_links (                               -- totals only: nothing about a person, see app/routes/shared.py
  day date NOT NULL, kind text NOT NULL CHECK (kind IN ('level', 'results', 'plain')),
  opened int NOT NULL, started int NOT NULL, PRIMARY KEY (day, kind));
CREATE TABLE settings (key text PRIMARY KEY, value jsonb NOT NULL, changed_at timestamptz NOT NULL DEFAULT now());
INSERT INTO settings (key, value) VALUES
  ('answers_needed', '{"normal": 3, "close_or_disputed": 5}'), ('max_answers', '9'),
  ('model_calls_on', 'true'), ('uploads_on', 'true'), ('invitations_on', 'false'), ('new_helper_known_items', '5'), ('flags_needed', '2'),
  ('reviewers_needed', '{"normal": 1, "close_or_disputed": 2}'),
  ('sample_forms', '500'), ('checks_open', '600'), ('ai_daily_limit_usd', '25'),
  ('read_original_on', 'true'), ('maintenance_on', 'false'), ('recheck_sources_on', 'false');
-- First replies to changes sent with an Idempotency-Key, kept 24 hours, see app/idempotency.py. `who` is a keyed hash of the
-- caller and the key together. No status yet: still running. 409: done, but the reply held a secret, so it is not here.
CREATE TABLE idempotency (who text PRIMARY KEY, route text NOT NULL, body_sha text NOT NULL, status int, media_type text,
  reply bytea, at timestamptz NOT NULL DEFAULT now());
CREATE INDEX ON idempotency (at);
CREATE TABLE rate_limits (action text NOT NULL, who text NOT NULL, until timestamptz NOT NULL, tries int NOT NULL DEFAULT 1,
  PRIMARY KEY (action, who, until));
CREATE INDEX ON rate_limits (until);
