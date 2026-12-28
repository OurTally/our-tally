# How the parts fit together

Read this first. `db/schema/` is the source of truth for data. `app/db.py`, `app/storage.py`, `app/jobs.py` and `app/config.py` are shared: use them.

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
Vote fields for a form = its seat's candidates plus those six. A by-election 36A calls objected "Rejection Objected to". Details: `serial_number`, and others prefixed `detail_`. `detail_remarks` is what the officer wrote in the comments part.

## Station code
15 digits: county 3, constituency 3, ward 4, centre 3, stream 2. `004019009403001` = 004 / 019 / 0094 / 030 / 01.
Portal file: `https://forms.iebc.or.ke/result_forms/live/<election>/<post>/A/<county>/<constituency>/F36A-004-019-0094-030-01.PDF`
and ward form `…/live/12/3/B/004/F36B-004-019-0094-000-00.PDF`.

## Setting up and opening an election (app/opening.py)
- `GET /elections/{id}/setup` returns `loaded`, `expected_areas`, `problem_count`, `problems` (`{code, what}`, at most 500; `problems_cut` says whether there are more), `seats_not_confirmed` (every one, never cut) and `waiting_changes`. Each seat in `seats_not_confirmed` gives exactly one `ballot_order_not_confirmed`, and those come last, so the first `problem_count - len(seats_not_confirmed)` problems are the other kinds. Codes: `nothing_loaded`, `empty_area`, `ward_without_stations`, `gap_in_ballot_order`, `same_person_twice`, `wrong_form_type`, `wrong_number_of_areas`, `ballot_order_not_confirmed`.
- `GET /admin/elections/{id}/setup` gives an admin the same, and `GET /admin/forms/{id}/page` the first page of a form as a picture.
- `GET /admin/elections/{id}/ballot-order` -> `{seats: [{seat_id, office, area_code, area, candidates, list_sha256, confirmed, open, form_id}]}`. `form_id` is a real form to compare the order with, or null.
- `POST` the same address `{seat_id, list_sha256, reason}` confirms one seat. 409 `list_changed` when it is not the list that was looked at. Any later change to the list ends the confirmation, also when it is changed back.
- `POST /admin/elections/{id}/remove-candidate {seat_id, ballot_order, list_sha256, reason}`: takes out one candidate too many, before the seat opens and before anyone has read or typed a number for it. Else 409 `seat_is_open` or `candidates_fixed`.
- `POST /admin/elections/{id}/expected-areas {areas: {counties, constituencies, wards}, reason}`: needed when it is not a general election (47, 290, 1450).
- `POST /admin/elections/{id}/open {closed_seats, reason}` opens the election and every seat whose order is confirmed (`seats.opened_at`). `closed_seats` is how many seats the admin was told stay closed (0 if left out); 409 `seats_not_confirmed` when it is another number. Any other problem, or no seat that is ready, stops it: 409 `setup_has_errors`.
- **Closed seats.** Confirming the order of a seat in an open election opens that seat, unless it has another problem. Until then its forms are stored and linked but not read, nobody can report them (409 `not_open_yet`), and public replies, stored sets and the log leave out the seat and its forms. `GET /elections/{id}/seats` counts them in `not_open` by office; asking for one gives 404 `not_open_yet`. `GET /uploads` still lists their files. When the seat opens, each waiting form gets one job. The database refuses any reading, result or task for a closed seat (db/schema/9_seats.sql). A seat never closes again. A seat added later starts closed.
- After opening, setup changes wait. `GET /admin/approvals/{id}` lists every row as `{row, new, old, changed}`; `old` is null for a new row and absent once decided. `POST` with `{approve, reason}`; 409 `newer_change_approved` when a change to the same rows that was sent later is already approved.
- `POST /admin/elections/{id}/ask-people {reason}` -> `{sent}`: while AI is down, gives waiting station forms to volunteers, 500 at a time.

## Comparing with IEBC's site (app/recheck.py)
Off until an admin sets `recheck_sources_on`. **Do not switch it on yet:** the scraper and this job each keep to one request every two seconds, but do not know of each other. They must first share one pace. Every 10 minutes it fetches up to 3 random files of the last day from their `source_url` and compares hashes: IEBC's host only, no redirects, one request every two seconds. No transaction is open during a download: a short one reserves the turn (`rate_limits`), and a second one saves the result only if the turn is still ours. Only one worker has the turn, and it ends by itself after 150 seconds. Anything that is not the file ends the round. A difference is looked at again after 20 minutes. Signs that IEBC replaced the file make a question for an admin (`source_questions` in the overview); otherwise uploads stop, `source_mismatch` goes in the public log and the job fails, which alerts us.

## Settling (app/settle.py) - the only code that writes `field_results` or changes `votes_status`
- `vote_fields(c, version_id) -> list[str]`
- `settle_ai(c, version_id, generation, values: dict[str, Value]) -> bool` accept a whole set the models agreed on. It finds and records the evidence itself: two saved readings of this generation, by different models, that say exactly these values. Both saw the same picture (`readings.raw.picture`: `prepared` or `original`), or one saw `both`; `marked` never counts. Without `prep.gate`, one must be `second_pass`. No evidence: ValueError
- `settle_task(c, task_id, answer, by: "people"|"reviewer", reason) -> bool` accept the answer to a task and close the task. `answer` is `{field: {as_written, value, mark}}`, with every vote field for `whole_form`. Save the claims or `review_cases` first and do not close the task yourself. The saved answers are counted again here against `tasks.answers_needed` or `reviewers_needed`. False: nothing changed (closed, cancelled by `reprocess`, replaced, or too few answers)
- `advance(c, version_id, generation, to: "preprocessed"|"escalated") -> bool` the only way workers move a form along; a repeated job gets False, so check the status after a crash
- `open_task(c, version_id, kind, field, reason, printed=None, generation=None) -> str | None` create or reuse the live task; sets `under_review` or `needs_people`. Workers pass `generation`; a stale one gets None. `printed` is the number on a B form: the same difference is not asked twice
- `register_changed(c, *station_ids) -> None` call once after changing `registered_voters`, in the same transaction. A counted form that no longer fits its register stops being counted until a reviewer approves it
- `is_current(c, version_id) -> bool`
`Value` is a frozen dataclass: `as_written: str`, `value: int | None`, `mark: "written"|"blank"|"dash_only"|"unreadable"`.
- `make_current(c, form_id, version_id) -> None` the only way to point a form at a version: cancels the old version's open tasks and claims, removes comparisons that used it, writes the audit row
- `reject_version(c, version_id, reason, decided_by) -> None` a reviewer found the file unusable: the form then has no current version, its station shows as missing, everything is kept and audited
- `reprocess(c, version_id, reason) -> int` raise `generation`, cancel its open tasks and claims, enqueue `preprocess`
- `retally(c, version_id, reason) -> int | None` for an admin (`POST /admin/versions/{id}/retally`, `{reason}`, or the button on the form's page): `reprocess` after setting aside what volunteers and reviewers decided about the votes. The form may cost as much as a new one again. None, and 409 `out_of_date`, when it was replaced or is being read
Lock order everywhere: `forms` row, then `form_versions`, then `tasks` (by id), then `field_results`. Check `current_version_id` again while holding the form lock. A B form is locked before station forms, and those in order of `forms.id`. Audit rows are written to the chain by the database at commit, so they never block other work; until then they cannot be read from `audit_log`.
**A counted form changes in one step.** A decision that changes a counted number waits in `proposed_results`, with the old set still counted, until the checks it causes are finished. Then the whole set is replaced. While it waits the field is `under_review`.
**What counts towards X:** the database view `counted_answers`, used by app/tasks.py and app/settle.py alike: the first counted answer from each network on a task, and of those only the first from each browser name on nearby networks (`wide_sha` with `agent_sha`), never from a suspended helper. So X always means X networks. Marks (`reports.network_sha`) are counted per network too, and a suspended reviewer's decision does not count.
**What no AI reading saw:** `ai_saw(c, task_id, answer) -> bool | None` compares an answer with the readings of this generation. When it is False, `settle_task` by people returns False and the task goes to a reviewer; None means there was no usable reading to compare with, and people settle as usual. One more case goes to a reviewer: the votes do not make the officer's total, few volunteers settled one of them, and an AI reading saw another number for it that does. Digits written over each other look like either; the sum points at the number and never decides it.
**Over the register:** only a reviewer's `whole_form` decision approves it, and only for exactly those figures and that register (`form_versions.over_approved`). Until then a new form is not counted, and a counted one keeps its old numbers.
`tasks.disputed` (a mark or a B form is behind it) decides the X and the number of reviewers; do not test `reason` for that. `tasks.ai_look` is `waiting`, `done` or `gave_up` for a mark that needs the AI's second look. Every reading must be saved with its `generation`; the database refuses results without matching evidence.
Once an election is open, candidates are fixed from the first file ever linked to the seat, even one that was replaced or rejected. In a draft they stay correctable until someone has read or typed a number.
All lock the form and version rows first (`FOR UPDATE`), and do nothing if the form was replaced. `generation` must match.
When a station form's votes settle, it calls `app.derived.refresh_for_station(c, station_id, seat_id)`.

## Checks before AI agreement counts (app/checks.py)
Two different models agree on every vote field, value and mark. Candidates sum to `total`; `total` = `valid`. `registered` equals the station register, or it is left out: turnout and the limit on votes use the register, so a doubt about this figure holds no votes back, asks nobody and buys no dearer reading. A figure that fewer than 5 volunteers typed and that is not the register's is withdrawn too. The page then shows the register's figure, named as IEBC's list. The API says `being_checked`. Votes plus rejected do not exceed registered. A box the ink check says is empty must not hold a number. Any failure escalates, then goes to people. Faults on the paper itself are flags, not reasons to change a number.

## JSON numbers
`settled_by` is `ai`, `people`, `reviewer` or `iebc`: a number our copy does not show, from the B form in `from_version` (`app/settling/filling.py`, flag `filled_from_b`; the comparison says `filled_in`, never `matches`).
`claims.answer`, `derived_rows.cells` and task results use `{field: {"as_written", "value", "mark"}}`. The database refuses a value on anything not `written`.

## Flags on a version
`total_left_blank`, `sums_differ` (when an officer added wrongly, `app.settle.settle_wrong_sum` tallies the candidates' votes and the total stays as written; `prep.wrong_sum` holds the exact figures this is true for), `total_includes_rejected` (one or both totals are the candidates' votes plus the rejected ballots. As IEBC does, our sums use the candidates' votes; the total stays as written), `over_register` (not counted until a reviewer decides), `incomplete`, `differs_from_register` (people confirmed a registered figure that is not the register's; turnout always uses `stations.registered_voters`), `same_file_two_stations`, `posted_under_other` (IEBC posted it under another station; see `app/swapped.py`), `cannot_be_opened` (kept, never current), `iebc_disregarded` (IEBC marks the form "Disregarded": a reviewer decides, and its votes stay until then).

## Marking something as wrong
Marking never removes or hides votes. It opens a check; only a decision changes the tally.
- **Anyone, from a form page:** `POST /reports {version_id, problem, field?, note?}`. `wrong_number` opens a `number` task for that field; `wrong_station` a `station` task (field `station`); `wrong_form`, `bad_photo` and `other` a `whole_form` task (field `whole_form`). All use reason `report`, so the numbers stay counted and show as under review. Volunteers get a reported form only after the AI has read it, or when staff send it to them during an outage. A form with another station's code on it counts only after a reviewer confirmed the station. One exception, `app/swapped.py`: when IEBC posted two forms of one seat under each other's station, and on both the QR code and the printed code name the other's, the files change places by themselves, are read again there, and carry the flag `posted_under_other`.
- **A helper, during a task:** `POST /claims/{id}/flag {problem}` (`wrong_row`, `bad_close_up`, `wrong_station`, `wrong_form`, `bad_photo`) instead of guessing. The claim becomes `flagged` and is not an answer. When `flags_needed` different trusted helpers flag one task: `wrong_row` or `bad_close_up` on a `number` task cancels it and opens a `whole_form` task; anything else sends the task to a reviewer. Flags are limited like skips. The reply is always `{"received": true}`.
- **A reviewer** reads a number without the candidate's name (`fields` say "Number", `row` which line of the form) and without a reason: an empty one is stored as "Read from the photo". Moving a form to another station or `not_usable` needs a public reason of at least 10 letters, else 422 `reason_missing`. Doubts are handed out before random checks, and forms with the fewest open numbers first. `not_usable` means: wrong form or unreadable photo. That is the only way marking takes a form out of the count: `app.settle.reject_version`.
- **Order:** the AI looks again first, then people. A mark opens its task and enqueues one `second_pass` job for that version (once per version and generation, so marks cannot run up the AI bill). In that case second_pass only re-reads the marked fields and stores what it saw in `tasks.ai_recheck`; if it differs from the counted number the task moves to priority 1. It never settles or closes a task that came from a mark, and helpers are never told. When X people agree, it passes.
- `with_reviewer` in `GET /forms/{id}`: the form is not tallied yet and only a reviewer can go on, so the page does not send volunteers there.
- **Every mark is reviewed, and the outcome is public.** `GET /forms/{id}` lists `marks`: `{problem, field, count, outcome, reason, decided_at}`, one per task, never notes or who sent it. `outcome` comes from the task: `checking` (open), `with_reviewer`, `corrected` (the number changed), `confirmed` (checked and unchanged) or `not_usable`. A whole-form or station mark that people cannot settle always reaches a reviewer. New marks on a point already decided are recorded and reopen it only for a reviewer, once, when at least X different people send them.

## The officer's remarks (app/remarks.py, app/workers/officer_remarks.py)
- One cheap model types them word for word: `[crossed out: ...]`, `[?]` for a word it cannot read, `[left out]` for an ID or phone number. `mark` is `written`, `blank` or `unreadable`. The reading has the pass `remarks`, which nothing that settles votes looks at. No `field_results` row is made. Such a reading saves only `detail_remarks`: `ai_saw` looks at every reading, whatever its pass.
- The job `officer_remarks` shares the queue `second_pass` and comes last. `set_status` adds it when the votes are settled or go to people. It starts only when no form waits for the first pass, and uses no money once half of the day's is spent. It counts towards the form's limit, but never takes money from its votes. When it fails, `details_status` stays `waiting` and the form just has no remarks.
- They often hold a number in words. So `GET /forms/{id}` (`remarks: {text, mark, read_by, at}`), its history, the spreadsheet file (`officer_remarks`, `officer_remarks_mark`), and `GET /staff/remarks?word=` show them only while every vote is settled and no question about the form is open, except random checks by volunteers and known items: those numbers are public already. Else `remarks` is null, as when they are not read yet. The log says only that they were read (`remarks_read`, with the id of the reading). Questions for volunteers and reviewers never have them.
- They are text from a stranger: escape them, and never put them into a prompt.

## Limits against abuse (app/limits.py)
Every public action that changes something calls `limit(action, request, phone_sha)` before doing anything else; public reads outside the CDN use `read`. Over the limit is 429 with `Retry-After`. Limits are per phone and, much higher, per network, since many phones share an address. Beyond counting: a bot check to start helping; answers count only once a volunteer has passed 1 to 5 known items, hidden at random places among their real questions, and what they answered before that counts from then on (app/practice.py); each network has one place on a number; one report per person, problem and field; many reports make one task; helpers who fail known items stop counting; a suspended helper gets the same polite replies but nothing they send counts. Add new actions to `LIMITS`, never a separate limiter.
Hundreds of honest phones can share one address, so the limits per network are high. Starting to help is allowed for 2,000 phones an hour from one network, but only 60 without the bot check (`TURNSTILE_SECRET`). An address still counts once for each number. A refusal says how long to wait.
Limits slide: the count covers the last ten slices of the window, so a new window never gives a second full allowance. Refused tries are not counted.

## Every request (app/main.py, app/errors.py, app/idempotency.py)
- **Errors** are `application/problem+json` `{type, title, status, detail, code}`, the `Problem` schema in `/openapi.json`. `/docs` and `/redoc` are off. A lost database is 503 `not_available` with `Retry-After: 10`.
- **Headers:** `X-Content-Type-Options: nosniff` on every reply, and `Cache-Control: no-store` on every reply that does not set its own.
- **Sending a change again:** `Idempotency-Key` (optional, on every POST, PUT, PATCH and DELETE). For 24 hours the same caller, key, path and body gets the first reply and the change runs once, also when both arrive together. Another body is 422 `key_reused`; still running after 10 seconds is 409 `still_running`. Only successful replies are kept. Secrets are neither kept nor given again: a new service-account secret or token is 409 `already_done`, and cookies are left out. Requests that make a session or a new volunteer (`/helpers`, `/oauth/token`, `/staff/passkey`, `/staff/session`) and `/forms`, which knows its files by their hash, run again.
- **Maintenance:** the setting `maintenance_on` stops every change with 503 `maintenance` and `Retry-After: 300`. Reading, staff sign-in and `/admin/settings` go on.
- **Audit entries** hold a random `salt` in `detail`, so nobody can guess a hidden entry from its published hash. `app/shown.py` leaves it out of what is published until the entry is public.
- Database connections use UTC.

## Tasks for volunteers (app/handout.py, app/tasks.py, app/answers.py, app/flags.py)
- `handout.py` finds a free task and says what a volunteer is told, `tasks.py` takes answers and counts them, `answers.py` reads what was typed, `flags.py` handles "something is wrong".
- `POST /tasks/next` gives `{claim_id, kind, question, row_label, close_up_url, whole_row_url, whole_form_url, expires_at, election}`, and `fields` for a whole form. `election` is `{name, held_on}`. The polling station is left out: with its name, anyone could copy a known answer from the form's page. **No name could sway the reader:** `row_label` is null for a number, and the fields of a whole form are "Row 1", "Row 2" and the totals. The number is a random one this helper has not seen, by form version and field, so a task made again counts as seen; not from the form they had last while another is free. A number they saw but did not answer comes back only when nothing unseen is left, an answered one never. Known items are mixed in for a new helper, 1 to 5 in all, and never when no real number is left for them, unless passing makes their earlier answers count. While they hold a claim they get the same one again. The optional `{leave: claim_id}` first gives back that claim: the page sends it when it is opened again. The same request sent twice gives the same new claim. After 60 releases in 10 minutes the claim is kept, without an error. `close_up_url` shows only the number (`prep.asks`), `whole_row_url` the whole row (`prep.boxes`), neither with a candidate's name, which only the whole form shows; both are null for a whole form. With nothing to give it replies 204; the header `Nothing-Left: answered-nearby` means that numbers are open, but others on this network have already answered: come back later, or use another network. All three pictures need the claim's token and end with the claim. Nothing says what the AI or the ink check saw.
- Volunteers do not know station codes, so `station` tasks go straight to reviewers: the database does this for every new one.

## Sessions (app/sessions.py)
Every helper request calls `touch(c, request, helper_id)`, and each claim records the `session_id` it returns. A visit ends after 30 quiet minutes. Staff sessions record start, last seen, device and network hash, and can be ended. `GET /admin/sessions?kind=helper|staff&network=&cursor=` lists them with answers given, known items right and wrong, and how many helpers share the network; `DELETE /admin/sessions/{id}` signs staff out, or suspends that helper. Both are audited without ids of helpers. `GET /admin/suspects?since=` returns `app.abuse.suspects(c, since)`: sessions with warning signs (fails known items, too fast for a person, often overruled, avoids items, many cookies on one browser and network). It points staff to a session and never suspends anyone by itself.
**Lost trust (app/suspend.py):** when a volunteer is suspended or fails the known items, `check_again` asks again for every number that rests on their answer and that fewer than X people we still trust gave. The votes stay counted, marked under review. What a reviewer or a later check decided stands. Losing trust sets `helpers.recheck_due`; the job `check_again` runs every minute and opens at most 50 checks in one transaction. An admin who suspends a volunteer gets the first 50 back as `recheck`.
**Reviewers who also volunteer (app/own_work.py):** `staff.seen_as` keeps which volunteers a staff member's browser was, also when it forgets the phone, so nobody reviews their own answer.
**A reviewer corrects a decision (app/routes/corrections.py):** `GET /staff/decisions?form=` -> `{items: [{id, form_id, station, decided_at, mine, in_tally, numbers: [{field, label, as_written, value, mark}]}]}`: the last 100 decisions this person may correct, their own, or everybody's for an admin. `POST /reviews/{id}/correction {field, mark, as_written, reason}` -> `{settled}`. The earlier decision is never changed: the correction is a new decision on a new `number` task, and both are in the public log (`decision_corrected`, then `corrected`). A form in the tally keeps its votes, marked under review, until as many reviewers as for a marked number gave the same; so does a number that was corrected before, and a whole form with more votes than voters after a correction. So nobody can try numbers alone until they fit. Refused: `still_reading`, `decided_again`, `same_number`, `already_decided`, `your_own_report`.
**What a wrong decision had reopened:** when a number is decided again and everything adds up, `withdraw_questions` (app/settling/correcting.py) closes the questions that the earlier decision opened on numbers AI had settled (`check_withdrawn`), but none that was marked, flagged, or answered with another number.
**One person, one answer:** see `counted_answers` above. Honest people who look alike only cause one more person to be asked.
We identify a phone only by its cookie, session, network and browser, all kept as keyed hashes. No fingerprinting beyond that. Nothing about sessions is public. Visitors who only read are not tracked. Visit records are deleted after 90 days; answers stay.

## Volunteer leaderboard (app/leaderboard.py)
Only for volunteers who choose a name. Points give no say in the tally: nothing that settles numbers reads these tables.
- `GET /leaders` -> `{numbers_read: {this_week, all_time}, counted_to, top: [Row], you: Row | null, can_choose_name, notice?}`.
  `Row` is `{id, place, name, level, count}`. `top` has at most 10 rows, by `count` since the start. `this_week` starts on Monday in
  Nairobi. `you` is the caller's own row, or null without a name. `can_choose_name` is false after 3 names were struck off.
- `PUT /helpers/me/name {name}` -> 204. Joins or renames. 422 `name_not_valid` or `name_not_allowed`, 409 `name_taken`,
  403 `no_more_names`, 401 `not_started`. `detail` holds a plain sentence to show.
- `DELETE /helpers/me/name` -> 204. Leaves. `DELETE /helpers/me` removes the name too.
- `POST /leaders/{id}/report` (no body) -> `{received: true}`, always. Any visitor. Counts once for each network and
  never removes a name by itself. A renamed row has a new `id`.
- `GET /moderation/names?cursor=` (reviewer or admin) -> `{names: [{id, name, reports, first_reported_at}], next_cursor,
  struck: [{id, name, reason, reset, at, undone_at}]}`. Most reported first; `struck` holds the last 100.
- `POST /moderation/names/{id}/strike {reason, reset?}` (reviewer or admin) -> `{struck: true, reset}`. `reason` is `abusive`,
  `real_person`, `campaigning`, `advert` or `other`. The name goes at once, and nobody can use it or one that looks like it.
- `POST /moderation/names/{id}/undo {reason}` (admin; free text, public) -> `{undone: true, progress_stays_reset}`. The name may be chosen
  again; it does not return by itself. A reset cannot be undone.
- `notice: {name_removed: true, progress_reset}` comes once after a strike, in the first of these replies to that phone:
  `POST /helpers`, `POST /tasks/next` (200, not 204) or `GET /leaders`. With `progress_reset`, clear the count kept on the phone.

Rules:
- **Level** L needs `round(L ** 1.9)` answers, at most level 50, as in web/js/reward.js.
- **`count` is answers sent**, right or wrong, also on known items, so it never hints whether one was right. It is counted once an
  hour, up to the full hour. People who are suspended or no longer trusted leave `top` only with the first count of a
  new day, and `you` stays as it was.
- **Names:** 2 to 20 Latin letters, digits and spaces, no run of 7 digits. Case, accents, spaces and look-alikes (0 and O) make no
  difference when names are compared. Names of parties and candidates are refused: a whole name, two parts of one, or for
  president any part but the first.
- **Nothing links a name to a person:** `id` is random and belongs to the name. No reply or log row ties a name to a phone,
  answer or form. The public log says that a name was struck off, why, by which role and whether there was a reset, never the name.
- **Reset** happens at that phone's next request, so the log and the answers never change together. Points, level and trust
  go to zero and the known items start again. The volunteer row stays, so a number already answered is not offered again,
  a suspension stays and settled numbers stay. Answers on open tasks stop counting, as always when trust is lost.

## Shared links (app/routes/shared.py)
`POST /shared` with `{kind: "level" | "results" | "plain", step: "opened" | "started"}` adds one to today's total (day in Nairobi) and answers 204. The page sends `opened` once per phone and day, and `started` after the first answer of a phone that came by such a link. What it needs for that stays on the phone. We keep only `shared_links (day, kind, opened, started)`: no person, no address, and no link between the one who shared and the one who came. `GET /staff/shared` gives the last 30 days to staff. Anyone can call the route, so the totals are a hint and never decide anything.

## Pictures
The original file is never changed. Pre-process makes normalized copies: turned upright, straightened, cropped, and treated (light, contrast, colour) so handwriting is easy to read. A treatment is chosen by measured reading accuracy, never by looks alone, and must not erase faint strokes or dashes or make a blank look written. Each reading records which treatment and version it saw. People can always open the untreated photo.

Order of pictures, each step at most once per form:
1. First pass: both models read the pre-processed picture. Skipped if pre-process failed its checks.
2. Still in the first pass, if they cannot read it or disagree: both read the original, only turned upright and shrunk.
3. Still in the first pass, before a dearer model is asked: both get the close-up of the number tables in colour and normalized (`app/normalizer.py`). Not when only the paper is wrong.
4. Second pass: a stronger model gets the original and the pre-processed picture together. If the settings name more than one, the next is asked only when anything is still in doubt.
5. People.
Agreement is always between two different models on the same picture, and at least one of them must be from the first pass: the stronger models never confirm each other. A model never agrees with itself, and a value contradicted at a later step is a doubt.

## Forms are shown in full
Owner's decision, 28 Dec 2026, made knowing that forms carry agents' ID and phone numbers: show and read the whole form, cover nothing. We never extract, index, search or export those columns as data.

## Checking what the AI agreed on
Votes that two AI models agree on, and that pass the sums, count at once: tallied, not confirmed. Owner's decision, 28 Dec 2026: volunteers have only minutes, so they are asked where AI had trouble, never about a number that every reading saw alike. After doubts and marks from the public come the counted numbers that one of the AI readings saw differently, those of close races first. Votes stay counted while they are checked. A different answer from people goes through the normal rules.
- `app/sampling.py` does this every 5 minutes. It opens one `audit` task for each such number that only AI has settled (candidates, `total`, `valid`, `rejected`), never more than the setting `checks_open` at once. `objected` and `disputed` are in no total and mostly empty, so people get them only after a doubt or a mark. Nobody gets two numbers of one form in a row while another form of the same priority has one. Such a check changes nothing in public until an answer differs, and neither helpers nor the public log are told what it is for.
- **Random sample:** the setting `sample_forms`, 0 unless an admin changes it before an election opens. Every number on that many forms of each office is then asked about, before the others. Without it nothing measures how often two models agree on a wrong number: only the sums, the register, the ward form (B) and marks from the public can find one.
- **Provable:** `promise(c, election_id)`, called when an election opens, puts sha256(seed) and the size of the sample in the public log. The sample is, for each office, the stations with the lowest `sha256("{seed} {office} {station code}")`. `reveal` publishes the seed when the election is closed.
- **Close race:** the gap between the first two candidates is smaller than the number of registered voters at stations that are missing or still have such a number to check. Never name who leads.
- `error_rate(c, election_id)` gives, for each office, how many numbers and forms the AI got wrong, with 95% ranges, from the random sample only. Show `forms_waiting` beside it: until it is 0 the rate is early.

## What OCR is for
OCR helps, it never decides. It reads printed text (form type, station code, centre name) and finds the tables. It never reads handwriting: it was wrong more often than right. The ink check, which only says whether a box holds writing, may raise a doubt. OCR never counts as one of the two agreeing models and never settles a number. A printed station code links a form only on an exact match with the register.

## Queues
`preprocess` -> `first_pass` -> `second_pass`, each `task(version_id, generation)`. Then people, through `tasks`.
Speed (db/schema/9_pace.sql, app/workers/pace.py, settings in README.md): `start_job` gives a worker the next job only when its queue and every model it asks have room, so waiting jobs stay in the queue. `take_place` is asked just before the money for a call is set aside. Any code that asks a model goes through `reading.ask`, never around it. `slow_down` halves the speed for all workers after a 429 or 5xx. A job that finds no room raises `PutBack`: same place, no try counted. `GET /staff/health` gives for each queue `started_last_minute`, `limit_a_minute`, `at_its_limit` and `minutes_to_empty`, and `ai_models`.

## Public numbers
The rules are in `app/shown.py`, for every reply, download and stored set.
- **Hidden:** a number is shown only if it has a `field_results` row; otherwise `{"mark": "being_checked"}`. On a form that is not counted, a number is also hidden while it has a live task itself, or the whole form has. All other numbers are shown as soon as they are known, even when the sums then give the hidden one away (owner's decision, 28 Dec 2026). The photo always stays visible. With `under_review` true a number on a counted form stays shown and counted.
- **Flags:** `total_left_blank` and `differs_from_register` name one box, so they are hidden with the numbers. All other flags stay, because people must see why a form is not in the tally.
- **Our rules:** every stored set names the hash of each file listed in `app/rule_files.py`. A new file that decides what counts must be added there; tests/test_rule_files.py checks it.
- **Change log:** `published()` hides the text of a row that holds a hidden number, and its `salt`. Both come back when the number is final.
- **How far the forms are**, the same names in results, areas, stations, places, exports and stored sets. `forms_total` = `tallied` + `waiting` + `missing`.
  - `tallied`: the votes of the form are in the tally, whether AI or people read it. People correct what AI got wrong.
  - `confirmed`: a part of `tallied`, always shown beside it, never added to it. People or a reviewer confirmed every candidate, `total`, `valid` and `rejected`, and the form is not under review.
  - `waiting`: the form arrived but is not in the tally: not read yet, AI could not settle it, or held. `/results` also gives `held` (a part of `waiting`) and `under_review` (a part of `tallied`).
  - `missing`: we do not have the form.
  - On one form or station row `tallied` and `confirmed` are true or false. Candidates keep `ai_agreed` (votes read by AI) and `people_confirmed` apart.
  - `state` of one stream or station is `missing`, `waiting`, `tallied` (not confirmed yet) or `confirmed`.
- **Where the votes are:** `GET /results/spread?election=&seat=&area=` gives `result` (the reply of `/results` at the same moment) and `items`: the areas directly inside, or in a ward its polling stations, each with counts of forms and `votes` (`{candidate_1: 45}`). The same forms count, so the items add up to `result`. `votes` is null on a form that is not tallied, and one number is null when nobody wrote it.
- **Turnout so far:** `voted` (votes for candidates plus rejected) divided by `turnout_registered_voters`, the registered voters of the same forms. Only tallied forms with all of those numbers written, and a register above 0, are used: `turnout_forms` of `forms_total`. It is a share (0.531), null when no form can be used, never capped. `over_register` is the number of tallied forms with more votes than registered voters. `registered_voters` is everyone there, also at stations still to come: never divide by it. Registered voters always come from the register.
- **Drafts:** an election with status `draft`, and everything in it, does not exist in public: 404, or left out of lists. Use `election_exists` or `PUBLIC_FORM` in every new public query. The change log keeps the place, action and hash of such a row, but its `detail` is empty until the election opens. Admins see drafts through `/admin/...` only, and the scraper through `/elections/{id}/setup`.
- **Caching:** public GET replies are the same for everyone and carry `Cache-Control: public, max-age=5`. The server gives `/results` again for ten times as long as it took to add up, at least 2 and at most 30 seconds: one constituency is fresh within seconds, the whole country within half a minute. Never put that on a reply that sets a cookie.
- **Newer results** (`GET /results/stream?election=&seat=`, `text/event-stream`, for our own pages and not in the API docs): `event: changed`, `data: {"seat", "number", "spread"}`. When the number grew while the page listened, the message also has `results` (the reply of `/results` for the whole seat) and, when there are fewer than 13, `areas` (the reply of `/elections/{id}/areas` inside the place that votes). `number` only grows; it is the place in the change log of the seat's last public change. The present number comes at once and again every 25 seconds. Without `results`, or for a part of the seat, ask `/results` within `spread` seconds, at a random moment, with `v=<number>`; if the `number` in the reply is lower, that was an older copy: ask again. A new message comes at most every 7 seconds, less often when many are connected. 503 and 429 mean too many streams: ask `/results` every `poll_seconds` instead. Every change of a figure in `/results` needs an action in `CHANGES` (`app/totals.py`), or open pages never hear of it. Only `confirmed` and `under_review`, which our page does not show, may change without a message.
- **Settings for the browser:** `GET /config` gives `poll_seconds` (`POLL_SECONDS` in `.env`, 120) and `turnstile_site_key`. Settings that a page needs go there, each by name, never a secret.

## Addresses of pages (db/schema/8_addresses.sql, app/addresses.py)
`/2027/president/tana-river/galole/chewani/<polling station>/stream-2`: election, office, county, constituency, ward, station. `stream-N` is there only when the station has more than one stream; a form that adds up others ends with `form-34b`. An election, its areas and its stations each get a `slug` when it opens. It never changes, also when the name is corrected; a second place with the same name in the same area gets `-2`. Drafts have none.
- `GET /elections` and `GET /elections/{id}/areas` give `slug`. Each stream in `/places`, each form in `/stations/{id}`, and `/forms/{id}` give `address`, the same before and after the form arrives. Use it as it is.
- Every reply says `X-Robots-Tag: noindex` (app/errors.py), so nothing is shown by search engines before launch. `SEARCH_ON=true` lets them show the results pages of areas where a seat is voted for, every level for president, `/`, `/faq`, `/find` and `/corrections`; all others stay out.
- Pages (app/routes/pages.py, app/pages.py, app/who_leads.py, app/form_pages.py, app/find_page.py): the server writes the numbers into the HTML, from the functions behind the API, and the scripts draw them again and keep them new. A headline or a progress text that changes in web/js/lead.js changes in app/who_leads.py or app/pages.py too; tests/ui/lead_cases.py holds both to the same words. The `<head>` never has votes, names of candidates or how much is tallied: others keep it for days.
- `/help?level=7` (1 to 50) has a preview of its own, with web/share/level-7.png.
- Public JSON has an `ETag` and is compressed (app/small.py). With `If-None-Match` an unchanged reply is 304 without a body.

## Finding uploads again (`GET /uploads?election=&after=&limit=`)
For the scraper, with its token: everything that account sent for the election, repeats too, oldest first. Items have the fields of `GET /uploads/{upload_id}` and `source_url`, `fetched_at`, `disregarded` and `place` (`{county, constituency, ward, centre, stream}`, null while no form fits). `limit` is at most 2000; go on with `next_cursor` as `after`. It works for drafts and closed elections, and the upload limit does not apply. A file without a form is listed under the election named when it first arrived.

## Finding a place (`GET /places?election=&q=&area=&office=&cursor=&limit=`)
People look for a school, not a code. One item for each polling centre, by name, always with all its streams: `{name, ward, constituency, county, stations: [{id, stream, state, form_id, address}]}`. `q` is words from the name of the centre or of its ward, constituency or county, in any order, or the start of a station code. Accents, apostrophes and punctuation do not matter, and the short forms of the register (PRI, SCH, SEC, ST) are known (`app/place_search.py`). Names that begin with `q` come first, then words that begin with it, then matches inside a word. The names are kept in memory, 46,000 of them, and read again after every approved setup change. `area` is any area. Everything is about one `office`; without it, the first one of the election, named in the reply. `limit` is at most 200.
Each centre and stream, each area in `/elections/{id}/areas?office=`, and each station in `/stations?office=` also has the counts of forms and the turnout figures above. Without `office`, the last two count the forms of all offices, and their turnout is null.
`/find` looks a name up in every open election, one request for each, and names the election under each place when more than one is open.
Public pages need no station code. Codes stay in `/stations`, `/forms`, the exports and the search.

## Ports on the host (all bound to 127.0.0.1)
Postgres 55432, S3 57070, API 58000.

## Tests
`TEST_DB=test_<yours> uv run pytest tests/test_<yours>.py`. Real Postgres and storage; paid AI calls are always faked.
