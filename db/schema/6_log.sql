-- Public change log: insert only, each row carries the hash of the row before it -------------------------------
CREATE TABLE audit_log (seq bigint PRIMARY KEY, at timestamptz NOT NULL, actor text NOT NULL, action text NOT NULL,
  detail jsonb NOT NULL, prev_hash text NOT NULL, hash text NOT NULL);
CREATE INDEX ON audit_log ((detail->>'version_id'), action);
CREATE INDEX ON audit_log ((detail->>'election_id')) WHERE action = 'file_received';
-- The newest change of a seat, see app/live.py.
CREATE INDEX ON audit_log ((detail->>'form_id')) WHERE detail ? 'form_id';
CREATE INDEX ON audit_log ((detail->>'election_id')) WHERE action = 'setup_saved';
-- What an admin confirmed before opening is read back from here, see app/opening.py.
CREATE INDEX ON audit_log ((detail->>'election_id')) WHERE action IN ('ballot_order_confirmed', 'ballot_order_changed', 'expected_areas_set');
-- Rows wait here until the end of their transaction. Only then is the chain locked, so nothing waits for a form or task
-- while holding it. Within its own transaction a new row is therefore not in audit_log yet.
CREATE TABLE audit_waiting (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, actor text NOT NULL, action text NOT NULL,
  detail jsonb NOT NULL);
CREATE FUNCTION audit_write() RETURNS trigger LANGUAGE plpgsql
  SECURITY DEFINER SET search_path = public, pg_temp AS $$  -- so the app needs no right on audit_waiting
BEGIN
  INSERT INTO audit_log (actor, action, detail) VALUES (NEW.actor, NEW.action, NEW.detail);
  DELETE FROM audit_waiting WHERE id = NEW.id;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER audit_write AFTER INSERT ON audit_waiting DEFERRABLE INITIALLY DEFERRED
  FOR EACH ROW EXECUTE FUNCTION audit_write();
CREATE FUNCTION audit_chain() RETURNS trigger LANGUAGE plpgsql
  SECURITY DEFINER SET search_path = public, pg_temp AS $$  -- so the app needs no right on audit_waiting
DECLARE last audit_log;
BEGIN
  IF pg_trigger_depth() = 1 THEN  -- a direct insert, not one from audit_write
    INSERT INTO audit_waiting (actor, action, detail) VALUES (NEW.actor, NEW.action, NEW.detail);
    RETURN NULL;
  END IF;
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
CREATE TRIGGER checked_numbers_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON checked_numbers FOR EACH STATEMENT EXECUTE FUNCTION never_change();
CREATE TRIGGER sightings_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON sightings FOR EACH STATEMENT EXECUTE FUNCTION never_change();
CREATE TRIGGER corrections_fixed BEFORE UPDATE OR DELETE OR TRUNCATE ON corrections FOR EACH STATEMENT EXECUTE FUNCTION never_change();
