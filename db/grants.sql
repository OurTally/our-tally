-- What the API and the workers may do. app/setup.py runs this as the owner on every start, so a right removed here is
-- really taken away. {role} and {db} are filled in there. A new table or column needs its line here.

REVOKE ALL ON DATABASE {db} FROM PUBLIC;                 -- no temporary tables: one named audit_log could fool a trigger
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, {role};
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, {role};
GRANT CONNECT ON DATABASE {db} TO {role};
GRANT USAGE ON SCHEMA public TO {role};
GRANT SELECT ON ALL TABLES IN SCHEMA public TO {role};
-- A program that hangs must not keep others waiting for its locks. app/setup.py has just cleared older settings.
ALTER ROLE {role} IN DATABASE {db} SET idle_in_transaction_session_timeout = '60s';
ALTER ROLE {role} IN DATABASE {db} SET lock_timeout = '30s';
REVOKE ALL ON audit_waiting FROM {role};                 -- only the audit triggers use it, with the owner's rights

-- Insert only: nothing here can be changed or removed afterwards.
GRANT INSERT ON audit_log, readings, reading_values, sightings, corrections, checked_numbers TO {role};

-- Election setup. Codes, seats and ballot positions stay as they were first saved.
GRANT INSERT ON elections, areas, stations, seats, candidates, setup_changes TO {role};
GRANT UPDATE (name, held_on, status, opened_at, slug) ON elections TO {role};
GRANT UPDATE (name, parent_id, slug) ON areas TO {role};
GRANT UPDATE (centre_name, registered_voters, slug) ON stations TO {role};  -- a slug is written once: 8_addresses.sql
GRANT UPDATE (station_form_type, opened_at) ON seats TO {role};  -- a trigger lets a seat open once, and never close
GRANT UPDATE (name, party), DELETE ON candidates TO {role};  -- triggers refuse a DELETE once the seat is open or a number was read
GRANT UPDATE (state, decided_by, reason, decided_at) ON setup_changes TO {role};

-- Forms and results. The record of the original file is not in the list.
GRANT INSERT ON forms, form_versions TO {role};
GRANT UPDATE (current_version_id) ON forms TO {role};
GRANT UPDATE (form_id, votes_status, details_status, generation, flags, prep, over_approved, failed_reason)
  ON form_versions TO {role};
GRANT INSERT, UPDATE, DELETE ON field_results, proposed_results, comparisons TO {role};
GRANT INSERT, DELETE ON derived_rows TO {role};

-- Checking the AI. The secret seed and the sample itself are fixed once saved.
GRANT INSERT ON sampling, sampled_numbers TO {role};
GRANT UPDATE (revealed_at) ON sampling TO {role};

-- People's work.
GRANT INSERT, UPDATE ON helpers, tasks, claims, staff TO {role};
GRANT INSERT, UPDATE, DELETE ON review_cases, helper_sessions, staff_sessions, rate_limits, idempotency TO {role};
GRANT INSERT, DELETE ON invitations TO {role};
GRANT INSERT ON reports TO {role};
GRANT INSERT, UPDATE, DELETE ON leaderboard_names, leaderboard_reports TO {role};
GRANT INSERT, UPDATE (helper_id, told, undone_by, undone_at) ON leaderboard_strikes TO {role};
GRANT INSERT, UPDATE (opened, started) ON shared_links TO {role};
GRANT UPDATE (counted_to, checked_on, week, all_time) ON leaderboard TO {role};
GRANT UPDATE (task_id) ON reports TO {role};

-- Accounts, settings and costs. New service accounts are made by the owner, on the command line.
GRANT UPDATE (active, secret_hash) ON service_accounts TO {role};
GRANT INSERT, DELETE ON service_tokens TO {role};
GRANT INSERT, UPDATE (value, changed_at) ON settings TO {role};
GRANT INSERT, UPDATE (tokens_in, tokens_out, usd, billed_to, ok) ON costs TO {role};

-- The queues and their pace, which hold no part of the record.
GRANT INSERT, UPDATE ON paces TO {role};
GRANT INSERT, UPDATE, DELETE ON pace_use TO {role};
GRANT INSERT, UPDATE, DELETE ON procrastinate_jobs, procrastinate_events, procrastinate_workers,
  procrastinate_periodic_defers TO {role};
GRANT USAGE ON SEQUENCE procrastinate_jobs_id_seq, procrastinate_events_id_seq, procrastinate_periodic_defers_id_seq TO {role};
