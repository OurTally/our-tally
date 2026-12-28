# How the parts fit together

Read this first. `db/schema.sql` is the source of truth for data. `app/db.py`, `app/storage.py`, `app/jobs.py` and `app/config.py` are shared: use them.

## Rules
- Python 3.13, FastAPI, plain SQL through psycopg (no ORM). Sync `def` endpoints. Every change happens in one `with tx() as c:`.
- Strict types (`mypy app`), `ruff check`, short functions, plain names. No version numbers, no legacy support.
- Every change people could dispute writes one `audit(...)` row in the same transaction. Audit detail is public: no helper ids, cookies, IPs or keys.
- Blank is never zero. A value exists only when `mark` is `written`.
- Forms are public in full. Hide nothing on them. The only thing hidden is a number that is still being checked.
- Public pages never show model names: say "AI".
- We are independent: no IEBC, media or party branding, and say we are not official.
- Never print or commit `.env`. Never commit photos or PDFs.

## Field names (`field` everywhere)
`candidate_1` … `candidate_N` (ballot order), `total` (total in the candidate table), `registered`, `rejected`, `objected`, `disputed`, `valid`.
Vote fields for a form = its seat's candidates plus those six. A by-election 36A calls objected "Rejection Objected to". Details: `serial_number`, and others prefixed `detail_`.

## Station code
15 digits: county 3, constituency 3, ward 4, centre 3, stream 2. `004019009403001` = 004 / 019 / 0094 / 030 / 01.
Portal file: `https://forms.iebc.or.ke/result_forms/live/<election>/<post>/A/<county>/<constituency>/F36A-004-019-0094-030-01.PDF`
and ward form `…/live/12/3/B/004/F36B-004-019-0094-000-00.PDF`.

## Settling (app/settle.py) - the only code that writes `field_results` or changes `votes_status`
- `vote_fields(c, version_id) -> list[str]`
- `settle_ai(c, version_id, generation, values: dict[str, Value]) -> bool` accept a whole set the models agreed on
- `settle_field(c, version_id, field, value: Value, by: "people"|"reviewer", answers_needed, reason) -> None`
- `open_task(c, version_id, kind, field, reason) -> str | None` create or reuse the live task; sets `under_review` or `needs_people`
- `is_current(c, version_id) -> bool`
`Value` is a frozen dataclass: `as_written: str`, `value: int | None`, `mark: "written"|"blank"|"dash_only"|"unreadable"`.
- `make_current(c, form_id, version_id) -> None` the only way to point a form at a version: cancels the old version's open tasks and claims, removes comparisons that used it, writes the audit row
- `reject_version(c, version_id, reason, decided_by) -> None` a reviewer found the file unusable: the form then has no current version, its station shows as missing, everything is kept and audited
- `reprocess(c, version_id, reason) -> int` raise `generation`, cancel its open tasks and claims, enqueue `preprocess`
Lock order everywhere: `forms` row, then `form_versions` row, then `tasks` row, then `field_results`. Check `current_version_id` again while holding the form lock.
All lock the form and version rows first (`FOR UPDATE`), and do nothing if the form was replaced. `generation` must match.
When a station form's votes settle, it calls `app.derived.refresh_for_station(c, station_id, seat_id)`.

## Checks before AI agreement counts (app/checks.py)
Two different models agree on every vote field, value and mark. Candidates sum to `total`; `total` = `valid`. `registered` equals the station register. Votes plus rejected do not exceed registered. A box the ink check says is empty must not hold a number. Any failure escalates, then goes to people. Faults on the paper itself are flags, not reasons to change a number.

## JSON numbers
`claims.answer`, `derived_rows.cells` and task results use `{field: {"as_written", "value", "mark"}}`. The database refuses a value on anything not `written`.

## Marking something as wrong
Marking never removes or hides votes. It opens a check; only a decision changes the tally.
- **Anyone, from a form page:** `POST /reports {version_id, problem, field?, note?}`. `wrong_number` opens a `number` task for that field; `wrong_station` a `station` task (field `station`); `wrong_form`, `bad_photo` and `other` a `whole_form` task (field `whole_form`). All use reason `report`, so the numbers stay counted and show as under review.
- **A helper, during a task:** `POST /claims/{id}/flag {problem}` (`wrong_row`, `bad_close_up`, `wrong_station`, `wrong_form`, `bad_photo`) instead of guessing. The claim becomes `flagged` and is not an answer. When `flags_needed` different trusted helpers flag one task: `wrong_row` or `bad_close_up` on a `number` task cancels it and opens a `whole_form` task; anything else sends the task to a reviewer. Flags are limited like skips. The reply is always `{"received": true}`.
- **A reviewer** may decide `not_usable` with a public written reason: wrong form or unreadable photo. That is the only way marking takes a form out of the count: `app.settle.reject_version`.
- **Order:** the AI looks again first, then people. A mark opens its task and enqueues one `second_pass` job for that version (once per version and generation, so marks cannot run up the AI bill). In that case second_pass only re-reads the marked fields and stores what it saw in `tasks.ai_recheck`; if it differs from the counted number the task moves to priority 1. It never settles or closes a task that came from a mark, and helpers are never told. When X people agree, it passes.
- **Every mark is reviewed, and the outcome is public.** `GET /forms/{id}` lists `marks`: `{problem, field, count, outcome, reason, decided_at}`, one per task, never notes or who sent it. `outcome` comes from the task: `checking` (open), `with_reviewer`, `corrected` (the number changed), `confirmed` (checked and unchanged) or `not_usable`. A whole-form or station mark that people cannot settle always reaches a reviewer. New marks on a point already decided are recorded and reopen it only for a reviewer, once, when at least X different people send them.

## Limits against abuse (app/limits.py)
Every public action that changes something calls `limit(action, request, phone_sha)` before doing anything else; public reads outside the CDN use `read`. Over the limit is 429 with `Retry-After`. Limits are per phone and, much higher, per network, since many phones share an address. Beyond counting: a bot check to start helping; answers count only after the known items; the people who agree must come from at least two networks; one report per person, problem and field; many reports make one task; helpers who fail known items stop counting; a suspended helper gets the same polite replies but nothing they send counts. Add new actions to `LIMITS`, never a separate limiter.

## Sessions (app/sessions.py)
Every helper request calls `touch(c, request, helper_id)`, and each claim records the `session_id` it returns. A visit ends after 30 quiet minutes. Staff sessions record start, last seen, device and network hash, and can be ended. `GET /admin/sessions?kind=helper|staff&network=&cursor=` lists them with answers given, known items right and wrong, and how many helpers share the network; `DELETE /admin/sessions/{id}` signs staff out, or suspends that helper. Both are audited without ids of helpers. `GET /admin/suspects?since=` returns `app.abuse.suspects(c, since)`: sessions with warning signs (fails known items, too fast for a person, often overruled, avoids items, many cookies on one browser and network). It points staff to a session and never suspends anyone by itself.
**One person, one answer:** when counting towards X, answers whose sessions share both `network_sha` and `agent_sha` count once, and the X must span at least two networks. Honest people who look alike only cause one more person to be asked.
We identify a phone only by its cookie, session, network and browser, all kept as keyed hashes. No fingerprinting beyond that. Nothing about sessions is public. Visitors who only read are not tracked. Visit records are deleted after 90 days; answers stay.

## Queues
`preprocess` -> `first_pass` -> `second_pass`, each `task(version_id, generation)`. Then people, through `tasks`.

## Public numbers
A number is shown only if it has a `field_results` row; otherwise `{"mark": "being_checked"}`. With `under_review` true it stays shown and counted, marked under review.

## Ports on the host (all bound to 127.0.0.1)
Postgres 55432, S3 57070, API 58000.

## Tests
`TEST_DB=test_<yours> uv run pytest tests/test_<yours>.py`. Real Postgres and storage; paid AI calls are always faked.
