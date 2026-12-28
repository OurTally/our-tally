-- How fast the queues may be emptied, over all workers together. The limits are in .env; workers write them here when they
-- start, so the last one started decides for all. Safe to run again: `psql -f` adds this to a database that has forms.

CREATE TABLE IF NOT EXISTS paces (           -- one row for each queue, and for each AI model
  name              text PRIMARY KEY,
  per_minute        int NOT NULL DEFAULT 0,  -- jobs started, or requests to a model. 0: no limit
  tokens_per_minute int NOT NULL DEFAULT 0,
  jobs              int,                     -- a queue: the most at once in one worker
  models            text[] NOT NULL DEFAULT '{}',  -- a queue: what its jobs ask
  typical_tokens    numeric NOT NULL DEFAULT 8000,  -- what one request to this model needed lately
  cap               numeric,                 -- after trouble: requests a minute, growing again from `slow_until` on
  slow_until        timestamptz,             -- nothing is sent before this moment
  cut_at            timestamptz,
  why               text,
  trouble_at        timestamptz,             -- the last error of the provider that was not a plain "too many"
  trouble_with      text
);

-- What was used in each second. Rows only grow old: a worker that dies keeps nothing.
CREATE TABLE IF NOT EXISTS pace_use (
  name   text NOT NULL,
  second timestamptz NOT NULL,
  uses   int NOT NULL,
  tokens bigint NOT NULL,
  PRIMARY KEY (name, second)
);

-- Requests a minute allowed at this moment: a quarter more with each minute without trouble. NULL: no limit.
CREATE OR REPLACE FUNCTION pace_now(p paces, at timestamptz) RETURNS numeric LANGUAGE sql STABLE AS $$
  SELECT least(nullif(p.per_minute, 0),
    p.cap * power(1.25, least(60, greatest(0, extract(epoch FROM at - greatest(p.slow_until, p.cut_at)) / 60))))
$$;

-- Seconds until `more` uses with `extra` tokens fit; 0 when they fit now. The limit holds for any 60 seconds, and a tenth of
-- it for about 6 (`spread`), so the work is not sent all at once. Call it with the row of `paces` locked.
CREATE OR REPLACE FUNCTION pace_wait(p paces, more int, extra numeric, spread boolean DEFAULT true) RETURNS float LANGUAGE plpgsql AS $$
DECLARE
  at timestamptz := clock_timestamp();
  this timestamptz := date_trunc('second', at);
  most numeric := pace_now(p, at);
  tokens_most numeric := nullif(p.tokens_per_minute, 0);
  free timestamptz;
  u record;
BEGIN
  IF p.slow_until > at THEN RETURN extract(epoch FROM p.slow_until - at); END IF;
  IF most IS NULL AND tokens_most IS NULL THEN RETURN 0; END IF;
  most := CASE WHEN most IS NOT NULL THEN floor(greatest(1, most)) END;  -- greatest() skips a NULL
  SELECT coalesce(sum(uses), 0) AS uses, coalesce(sum(tokens), 0) AS tokens,
    coalesce(sum(uses) FILTER (WHERE second > this - interval '6 s'), 0) AS uses_now,
    coalesce(sum(tokens) FILTER (WHERE second > this - interval '6 s'), 0) AS tokens_now,
    min(second) FILTER (WHERE second > this - interval '6 s') AS first_now
    INTO u FROM pace_use WHERE name = p.name AND second > this - interval '63 s';
  -- One request larger than the whole limit goes when nothing else was sent: otherwise its form would wait for ever.
  IF u.uses + more > most OR u.tokens > 0 AND u.tokens + extra > tokens_most THEN
    SELECT max(second) + interval '63 s' INTO free FROM (SELECT second, sum(uses) OVER later AS uses, sum(tokens) OVER later AS tokens
      FROM pace_use WHERE name = p.name AND second > this - interval '63 s' WINDOW later AS (ORDER BY second DESC)) w
      WHERE w.uses + more > most OR w.tokens + extra > tokens_most;
  ELSIF spread AND u.uses_now > 0 AND (u.uses_now + more > ceil(most / 10) OR u.tokens_now + extra > ceil(tokens_most / 10)) THEN
    free := u.first_now + interval '6 s';
  END IF;
  RETURN CASE WHEN free IS NULL THEN 0 ELSE greatest(0.2, extract(epoch FROM free - at)) END;
END $$;

CREATE OR REPLACE FUNCTION pace_add(for_name text, at timestamptz, more int, extra numeric) RETURNS void LANGUAGE sql AS $$
  INSERT INTO pace_use VALUES (for_name, at, more, ceil(extra))
    ON CONFLICT (name, second) DO UPDATE SET uses = pace_use.uses + excluded.uses, tokens = pace_use.tokens + excluded.tokens
$$;

-- Take the next job of a queue, if the queue and every model it asks have room. Until then the job simply stays in the queue:
-- it keeps its place, and holds no worker, no connection and no try. `held` is what was set aside for its requests, in the
-- second `held_at`. Chores in the same queue ask no model, and the limits are not about them. Rows of `paces` are always locked queue first, then models by name.
CREATE OR REPLACE FUNCTION start_job(for_queue text, worker bigint, OUT job procrastinate_jobs, OUT held jsonb, OUT held_at timestamptz)
LANGUAGE plpgsql AS $$
DECLARE
  q paces;
  m paces;
  next_task text;
  room jsonb := '{}';
BEGIN
  held := '{}';
  -- Without locks first, because idle workers ask every second.
  IF NOT EXISTS (SELECT 1 FROM procrastinate_jobs j WHERE j.queue_name = for_queue AND j.status = 'todo'
                 AND (j.scheduled_at IS NULL OR j.scheduled_at <= now())) THEN RETURN; END IF;
  SELECT * INTO q FROM paces WHERE name = for_queue FOR UPDATE;
  IF FOUND THEN
    SELECT task_name INTO next_task FROM procrastinate_jobs j WHERE j.queue_name = for_queue AND j.status = 'todo'
      AND (j.scheduled_at IS NULL OR j.scheduled_at <= now()) ORDER BY j.priority DESC, j.id LIMIT 1;
    -- The officer's remarks take only what the votes leave over: no vote waits to be read, half of one worker stays free
    -- (with SECOND_PASS_JOBS=1 there is never a place for them),
    -- and the models of the first pass have room.
    IF next_task = 'officer_remarks' AND (EXISTS (SELECT 1 FROM procrastinate_jobs j WHERE j.queue_name = 'first_pass'
          AND j.status = 'todo' AND (j.scheduled_at IS NULL OR j.scheduled_at <= now()))
        OR (SELECT count(*) FROM procrastinate_jobs j WHERE j.task_name = next_task AND j.status = 'doing') >= coalesce(q.jobs, 2) / 2
        OR EXISTS (SELECT 1 FROM paces f JOIN paces p ON p.name = ANY (f.models) WHERE f.name = 'first_pass' AND pace_wait(p, 1, p.typical_tokens) > 0))
      THEN RETURN; END IF;
    IF next_task = for_queue THEN
      IF pace_wait(q, 1, 0) > 0 THEN RETURN; END IF;
      FOR m IN SELECT * FROM paces WHERE name = ANY (q.models) ORDER BY name COLLATE "C" FOR UPDATE LOOP
        IF pace_wait(m, 1, m.typical_tokens) > 0 THEN RETURN; END IF;
        room := room || jsonb_build_object(m.name, ceil(m.typical_tokens));
      END LOOP;
    END IF;
  END IF;
  job := procrastinate_fetch_job_v2(ARRAY[for_queue], worker);
  IF job.id IS NULL OR q.name IS NULL OR job.task_name <> for_queue THEN RETURN; END IF;
  held_at := date_trunc('second', clock_timestamp());
  held := room;
  PERFORM pace_add(for_queue, held_at, 1, 0);
  PERFORM pace_add(key, held_at, 1, value::numeric) FROM jsonb_each_text(held);
  IF random() < 0.05 THEN DELETE FROM pace_use WHERE second < now() - interval '30 minutes'; END IF;
END $$;

-- A place for one request to a model, just before it is sent. `wait`: seconds to wait, or 0 when the place was given.
-- What start_job set aside for it moves to this second, because the limit is about the moment of sending.
CREATE OR REPLACE FUNCTION take_place(model text, need numeric, held numeric, held_at timestamptz, OUT wait float, OUT at timestamptz)
LANGUAGE plpgsql AS $$
DECLARE
  p paces;
BEGIN
  SELECT * INTO p FROM paces WHERE name = model FOR UPDATE;
  at := clock_timestamp();
  wait := 0;
  IF p.name IS NULL THEN RETURN; END IF;
  UPDATE pace_use SET uses = uses - 1, tokens = tokens - held WHERE name = model AND second = held_at;
  -- Also when it must wait: then the next job of this kind is not started before there is room for it.
  UPDATE paces SET typical_tokens = typical_tokens * 0.9 + need * 0.1 WHERE name = model;
  wait := pace_wait(p, 1, need, held IS NULL);
  IF wait = 0 THEN PERFORM pace_add(model, date_trunc('second', at), 1, need); END IF;
END $$;

-- The provider refused (`sure`) or failed. Everyone waits as long as it says, then goes on at half the speed. Requests that were on
-- their way when that happened do not halve it again. Any other error may be about
-- one form: it counts for all only when another form met one in the last minute. Returns the seconds to wait, or
-- NULL for that.
CREATE OR REPLACE FUNCTION slow_down(model text, form text, sent_at timestamptz, sure boolean, asked_wait float, reason text)
RETURNS float LANGUAGE plpgsql AS $$
DECLARE
  p paces;
  at timestamptz;
  used int;
  seconds float := least(86400, coalesce(asked_wait, 10));
  until timestamptz;
BEGIN
  SELECT * INTO p FROM paces WHERE name = model FOR UPDATE;
  at := clock_timestamp();  -- after waiting for the lock
  until := at + make_interval(secs => seconds);
  IF p.name IS NULL THEN RETURN CASE WHEN sure THEN seconds END; END IF;
  IF NOT sure THEN
    UPDATE paces SET trouble_at = at, trouble_with = form WHERE name = model;
    IF NOT coalesce(p.slow_until > at OR p.trouble_at > at - interval '1 minute' AND p.trouble_with <> form, false) THEN
      RETURN NULL;
    END IF;
  END IF;
  IF p.cut_at >= sent_at THEN
    UPDATE paces SET slow_until = greatest(p.slow_until, until) WHERE name = model AND asked_wait IS NOT NULL;
    RETURN greatest(0, extract(epoch FROM greatest(p.slow_until, CASE WHEN asked_wait IS NOT NULL THEN until END) - at));
  END IF;
  -- The speed before it: over a minute, or lately when the work has only just begun.
  SELECT greatest(2, sum(uses), 10 * sum(uses) FILTER (WHERE second > at - interval '6 s')) INTO used
    FROM pace_use WHERE name = model AND second > at - interval '63 s';
  UPDATE paces SET cap = greatest(1, floor(least(pace_now(p, at), used) / 2)), cut_at = at,
    slow_until = greatest(p.slow_until, until), why = reason WHERE name = model;
  RETURN extract(epoch FROM greatest(p.slow_until, until) - at);
END $$;

-- Back into the queue at its old place, without counting a try. When the same job was added meanwhile, that one does the work.
CREATE OR REPLACE FUNCTION put_job_back(job_id bigint, seconds float) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  mine text;
BEGIN
  SELECT queueing_lock INTO mine FROM procrastinate_jobs WHERE id = job_id;
  PERFORM pg_advisory_xact_lock(hashtextextended(mine, 0));  -- the lock of app.jobs.enqueue
  UPDATE procrastinate_jobs SET worker_id = NULL, scheduled_at = clock_timestamp() + make_interval(secs => seconds),
    status = (CASE WHEN EXISTS (SELECT 1 FROM procrastinate_jobs WHERE queueing_lock = mine AND status = 'todo')
              THEN 'aborted' ELSE 'todo' END)::procrastinate_job_status
    WHERE id = job_id AND status = 'doing';
END $$;
