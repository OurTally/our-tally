-- Opening a seat ------------------------------------------------------------------------------------------------
-- An admin confirms the order of the candidates, seat by seat, because a wrong order gives votes to the wrong people.
-- Until then a seat is not open: its forms are kept, but nothing may be read from them or decided about them.

CREATE FUNCTION seat_opens() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN RAISE EXCEPTION 'a new seat is not open' USING ERRCODE = 'check_violation'; END IF;
  IF OLD.opened_at IS NOT NULL THEN RAISE EXCEPTION 'an open seat stays open' USING ERRCODE = 'check_violation'; END IF;
  PERFORM 1 FROM elections WHERE id = NEW.election_id AND status = 'open' FOR SHARE;
  IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM candidates WHERE seat_id = NEW.id) THEN
    RAISE EXCEPTION 'a seat opens only in an open election, with its candidates' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER seat_starts_closed BEFORE INSERT ON seats FOR EACH ROW WHEN (NEW.opened_at IS NOT NULL) EXECUTE FUNCTION seat_opens();
CREATE TRIGGER seat_opens BEFORE UPDATE OF opened_at ON seats FOR EACH ROW
  WHEN (NEW.opened_at IS DISTINCT FROM OLD.opened_at) EXECUTE FUNCTION seat_opens();

-- A file without a form belongs to no seat yet, so people can still be asked for its station.
CREATE FUNCTION seat_is_closed(form text) RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT 1 FROM forms f JOIN seats s ON s.id = f.seat_id WHERE f.id = form AND s.opened_at IS NULL) $$;
CREATE FUNCTION only_when_open() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF seat_is_closed((SELECT form_id FROM form_versions WHERE id = NEW.version_id)) THEN
    RAISE EXCEPTION 'the seat of % is not open', NEW.version_id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER only_when_open BEFORE INSERT ON readings FOR EACH ROW EXECUTE FUNCTION only_when_open();
CREATE TRIGGER only_when_open BEFORE INSERT OR UPDATE OF version_id ON field_results FOR EACH ROW EXECUTE FUNCTION only_when_open();
CREATE TRIGGER only_when_open BEFORE INSERT ON proposed_results FOR EACH ROW EXECUTE FUNCTION only_when_open();
CREATE TRIGGER only_when_open BEFORE INSERT ON tasks FOR EACH ROW EXECUTE FUNCTION only_when_open();

-- Nor may a file that was read already, or is counted, come to a seat that is not open. Its station is no vote.
CREATE FUNCTION no_votes_on_closed_seat() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF seat_is_closed(NEW.form_id) AND (NEW.votes_status IN ('ai_agreed', 'people_confirmed', 'under_review')
      OR EXISTS (SELECT 1 FROM readings WHERE version_id = NEW.id)
      OR EXISTS (SELECT 1 FROM field_results WHERE version_id = NEW.id AND field <> 'station')) THEN
    RAISE EXCEPTION 'the seat of % is not open', NEW.id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER no_votes_on_closed_seat BEFORE INSERT OR UPDATE OF form_id, votes_status ON form_versions
  FOR EACH ROW WHEN (NEW.form_id IS NOT NULL) EXECUTE FUNCTION no_votes_on_closed_seat();
