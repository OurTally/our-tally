-- Rules across tables, which hold whatever the application does -------------------------------------------------

-- A form is counted only with all its numbers. Not the registered voters: turnout uses the register. Checked at commit, because a form settles in several steps.
CREATE FUNCTION counted_form_is_whole() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE version text;
BEGIN
  IF TG_TABLE_NAME = 'form_versions' THEN version := NEW.id;
  ELSE
    version := OLD.version_id;
    PERFORM 1 FROM form_versions WHERE id = version FOR SHARE;  -- else two transactions could each miss the other's half
  END IF;
  IF EXISTS (SELECT 1 FROM form_versions v LEFT JOIN forms f ON f.id = v.form_id
      WHERE v.id = version AND v.votes_status IN ('ai_agreed', 'people_confirmed', 'under_review')
        AND (f.station_id IS NULL OR NOT EXISTS (SELECT 1 FROM candidates WHERE seat_id = f.seat_id) OR EXISTS (
          SELECT 1 FROM (SELECT 'candidate_' || ballot_order FROM candidates WHERE seat_id = f.seat_id UNION ALL
              VALUES ('total'), ('rejected'), ('objected'), ('disputed'), ('valid')) need (field)
          WHERE NOT EXISTS (SELECT 1 FROM field_results r WHERE r.version_id = v.id AND r.field = need.field)))) THEN
    RAISE EXCEPTION 'form % cannot be counted without all its numbers', version USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER counted_form_is_whole AFTER INSERT OR UPDATE OF votes_status, form_id ON form_versions
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.votes_status IN ('ai_agreed', 'people_confirmed', 'under_review'))
  EXECUTE FUNCTION counted_form_is_whole();
CREATE CONSTRAINT TRIGGER counted_form_stays_whole AFTER DELETE OR UPDATE OF version_id, field ON field_results
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION counted_form_is_whole();

-- What makes two answers the same, as `same` in app/tasks.py: the mark and value of every field.
CREATE FUNCTION same_answer(answer jsonb) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT string_agg(concat_ws('=', e.key, replace(e.value->>'mark', 'dash_only', 'blank'), coalesce(e.value->>'value',
    CASE WHEN e.value->>'mark' = 'written' THEN upper(e.value->>'as_written') END)), '|' ORDER BY e.key) FROM jsonb_each(answer) e $$;

-- A task is decided only by the saved answers of enough people, or the saved decisions of enough reviewers, and then it
-- stays as it is: results rest on it. Later the people may be suspended and their visits forgotten, so this is
-- checked at the moment of the decision. Without a result the reviewers found the form not usable.
CREATE FUNCTION task_decided() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE same int; needed int := NEW.answers_needed;
BEGIN
  IF TG_OP = 'UPDATE' AND OLD.state IN ('agreed', 'resolved') THEN
    IF (NEW.id, NEW.version_id, NEW.kind, NEW.field, NEW.reason, NEW.state, NEW.result, NEW.answers_needed) IS DISTINCT FROM
       (OLD.id, OLD.version_id, OLD.kind, OLD.field, OLD.reason, OLD.state, OLD.result, OLD.answers_needed) THEN
      RAISE EXCEPTION 'task % is decided and cannot change', OLD.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.state = 'agreed' THEN
    SELECT count(*) INTO same FROM counted_answers WHERE task_id = NEW.id AND same_answer(answer) = same_answer(NEW.result);
  ELSE
    SELECT (value->>CASE WHEN NEW.disputed THEN 'close_or_disputed' ELSE 'normal' END)::int INTO needed
      FROM settings WHERE key = 'reviewers_needed';
    SELECT count(DISTINCT r.staff_id) INTO same FROM review_cases r JOIN staff s ON s.id = r.staff_id AND NOT s.suspended
      WHERE r.task_id = NEW.id AND same_answer(r.decision) = same_answer(coalesce(NEW.result, '{"not_usable": true}'));
  END IF;
  IF same < needed IS NOT FALSE THEN
    RAISE EXCEPTION 'task % has too few answers for this decision', NEW.id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER task_decided BEFORE INSERT OR UPDATE ON tasks FOR EACH ROW
  WHEN (NEW.state IN ('agreed', 'resolved')) EXECUTE FUNCTION task_decided();
CREATE TRIGGER task_stays_decided BEFORE UPDATE OF state ON tasks FOR EACH ROW
  WHEN (OLD.state IN ('agreed', 'resolved') AND NEW.state NOT IN ('agreed', 'resolved')) EXECUTE FUNCTION task_decided();

-- Emptying a table fires no row trigger, so it would pass every rule above and those in the other files.
CREATE FUNCTION never_emptied() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION '% cannot be emptied', TG_TABLE_NAME; END $$;
DO $$
DECLARE name text;
BEGIN
  FOREACH name IN ARRAY ARRAY['elections', 'areas', 'stations', 'seats', 'candidates', 'forms', 'field_results', 'proposed_results',
      'derived_rows', 'comparisons', 'tasks', 'claims', 'review_cases', 'reports', 'sampling', 'sampled_numbers'] LOOP
    EXECUTE format('CREATE TRIGGER never_emptied BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION never_emptied()', name);
  END LOOP;
END $$;
