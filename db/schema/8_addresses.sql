-- The addresses of public pages: /2027/president/tana-river/galole/chewani. Each name is written once, when its election
-- opens, and never changes after that, also when IEBC corrects the spelling of a place. A draft has none: nobody can see it.

CREATE FUNCTION slug_of(name text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT coalesce(nullif(trim(BOTH '-' FROM regexp_replace(
    regexp_replace(lower(normalize(name, NFKD)), '[\u0300-\u036f''\u2018\u2019\u02bc`]', '', 'g'), '[^a-z0-9]+', '-', 'g')), ''), 'place') $$;

-- Two places in one area can have the same name. The first by code keeps it, the next one gets "-2".
CREATE FUNCTION give_slugs(e text) RETURNS void LANGUAGE plpgsql AS $$
DECLARE r record; n int;
BEGIN
  UPDATE areas a SET slug = x.wanted FROM (
      SELECT DISTINCT ON (parent_id, slug_of(name)) id, parent_id, slug_of(name) AS wanted FROM areas
      WHERE election_id = e AND slug IS NULL ORDER BY parent_id, slug_of(name), code) x
    WHERE a.id = x.id AND NOT EXISTS (SELECT 1 FROM areas t WHERE t.parent_id = x.parent_id AND t.slug = x.wanted);
  FOR r IN SELECT id, parent_id, slug_of(name) AS wanted FROM areas WHERE election_id = e AND slug IS NULL ORDER BY code LOOP
    n := 2;
    WHILE EXISTS (SELECT 1 FROM areas WHERE parent_id = r.parent_id AND slug = r.wanted || '-' || n) LOOP n := n + 1; END LOOP;
    UPDATE areas SET slug = r.wanted || '-' || n WHERE id = r.id;
  END LOOP;

  UPDATE stations s SET slug = t.slug FROM stations t -- a new stream of a centre that has its name already
    WHERE s.election_id = e AND s.slug IS NULL AND t.ward_id = s.ward_id AND t.centre_code = s.centre_code AND t.slug IS NOT NULL;
  UPDATE stations s SET slug = x.wanted FROM (
      SELECT DISTINCT ON (ward_id, wanted) ward_id, centre_code, wanted FROM (
        SELECT DISTINCT ON (ward_id, centre_code) ward_id, centre_code, slug_of(centre_name) AS wanted FROM stations
        WHERE election_id = e AND slug IS NULL ORDER BY ward_id, centre_code, stream) c ORDER BY ward_id, wanted, centre_code) x
    WHERE s.ward_id = x.ward_id AND s.centre_code = x.centre_code
      AND NOT EXISTS (SELECT 1 FROM stations t WHERE t.ward_id = x.ward_id AND t.slug = x.wanted);
  FOR r IN SELECT DISTINCT ON (ward_id, centre_code) ward_id, centre_code, slug_of(centre_name) AS wanted FROM stations
      WHERE election_id = e AND slug IS NULL ORDER BY ward_id, centre_code, stream LOOP
    n := 2;
    WHILE EXISTS (SELECT 1 FROM stations WHERE ward_id = r.ward_id AND slug = r.wanted || '-' || n) LOOP n := n + 1; END LOOP;
    UPDATE stations SET slug = r.wanted || '-' || n WHERE ward_id = r.ward_id AND centre_code = r.centre_code;
  END LOOP;
END $$;

-- "2027" is a general election, which has a president. By-elections in the same month get "-2" and so on.
CREATE FUNCTION election_opens() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE wanted text := CASE WHEN EXISTS (SELECT 1 FROM seats WHERE election_id = NEW.id AND office = 'president')
    THEN to_char(NEW.held_on, 'YYYY') ELSE to_char(NEW.held_on, '"by-election-"YYYY-MM') END; free text := wanted; n int := 2;
BEGIN
  IF NEW.slug IS NULL THEN
    PERFORM pg_advisory_xact_lock(7003);
    WHILE EXISTS (SELECT 1 FROM elections WHERE slug = free) LOOP free := wanted || '-' || n; n := n + 1; END LOOP;
    UPDATE elections SET slug = free WHERE id = NEW.id;
  END IF;
  PERFORM give_slugs(NEW.id);
  RETURN NULL;
END $$;
CREATE TRIGGER election_opens AFTER INSERT OR UPDATE OF status ON elections FOR EACH ROW
  WHEN (NEW.status <> 'draft') EXECUTE FUNCTION election_opens();  -- also when it opens again, with places added since

-- A place that is added after its election opened.
CREATE FUNCTION places_added() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM give_slugs(id) FROM elections WHERE status <> 'draft' AND id IN (SELECT election_id FROM added);
  RETURN NULL;
END $$;
CREATE TRIGGER areas_added AFTER INSERT ON areas REFERENCING NEW TABLE AS added
  FOR EACH STATEMENT EXECUTE FUNCTION places_added();
CREATE TRIGGER stations_added AFTER INSERT ON stations REFERENCING NEW TABLE AS added
  FOR EACH STATEMENT EXECUTE FUNCTION places_added();

CREATE FUNCTION slug_stays() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'the address of a public page never changes' USING ERRCODE = 'check_violation'; END $$;
CREATE TRIGGER slug_stays BEFORE UPDATE ON elections FOR EACH ROW
  WHEN (OLD.slug IS NOT NULL AND NEW.slug IS DISTINCT FROM OLD.slug) EXECUTE FUNCTION slug_stays();
CREATE TRIGGER slug_stays BEFORE UPDATE ON areas FOR EACH ROW
  WHEN (OLD.slug IS NOT NULL AND NEW.slug IS DISTINCT FROM OLD.slug) EXECUTE FUNCTION slug_stays();
CREATE TRIGGER slug_stays BEFORE UPDATE ON stations FOR EACH ROW
  WHEN (OLD.slug IS NOT NULL AND NEW.slug IS DISTINCT FROM OLD.slug) EXECUTE FUNCTION slug_stays();
