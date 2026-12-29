# AGENTS.md

Guidance for coding agents (Claude Code, Codex, Cursor, OpenCode) working in this
repository. The same rules apply to every agent; personal configuration must not
weaken them.

OurTally is an independent, crowd-checked tally of Kenya's public election
results forms. A wrong number shown as right is the worst thing this code can do.

Read before editing:

| Topic | File |
| --- | --- |
| How the parts fit, field names, shared functions | `CONTRACT.md` |
| Data, and the rules the database enforces | `db/schema/` |
| Running it | `README.md`, `compose.yaml` |

A deeper `AGENTS.md`, if one is added, takes precedence in its folder.

## Project rules

These are the owner's decisions. Do not change them without asking.

- **Independent.** No affiliation with IEBC, any party or any media house. Use
  none of their branding, and say "not official" on public pages. **One exception:** a party's symbol and colour from the
  register of the Registrar of Political Parties (`app/parties.json`, `web/parties/`) stand beside its name, every party the same size.
- **Forms are public.** Show them in full. Never hide or blur anything on them.
- **Blank is never zero.** Keep what was written, the value and the mark apart.
- **Never change a number to make sums agree.** Faults on the paper are flags.
- **We tally without IEBC's sums.** A form is settled from its own paper only, as if IEBC's B and C forms did not exist. Those are
  compared with our tally afterwards. A difference asks people to look at our number again; it never picks one.
  **One exception:** a number that our copy does not show, because the scan is cut off or the writing is unclear, may be taken
  from IEBC's B form once that is read (`app/settling/filling.py`). Everything on that form must add up, the valid votes must be the
  same on both, and no digit we can see may differ. The form says so publicly, and never counts as a match with the B form.
- **An admin can ask for a form to be tallied again.** Every earlier answer about its votes is set aside, also from volunteers and
  reviewers, and the form starts from nothing. The reason and the old answers are public.
- **An officer who added wrongly:** the total is what the candidates' votes add up to, as IEBC does it. When two models read both
  pictures alike, no digit may be lost and the sum is the only fault, tally those votes at once, keep the written total, and flag
  the form (`sums_differ`). With weaker readings a reviewer decides. Ask
  volunteers only where a digit may be lost.
- **Rejected votes added to the total** (a common officer's mistake): do as IEBC does. When
  two models agree on every number and the only fault is that a total equals the candidates'
  votes plus the rejected votes, tally the candidates' votes, keep the written total, and flag
  it publicly. With 1 rejected vote, or stray ink in a box read as empty or 0, people decide.
  Not when every reading sees only a dash in the rejected, objected and disputed boxes and the votes add up: that is one line through empty boxes.
- **Two different models must agree,** and the checks must pass, before an AI
  reading counts. Doubt goes to the same models with a normalized picture beside the colour one, then to a dearer
  model, then to people.
- **A model runs only at the company that made it** (GPT at OpenAI, Claude at
  Anthropic), never at Bedrock, Azure, Vertex or another host.
- **X people must agree.** X is a setting, never a number in code. It is 1 for a number AI had trouble with, and then a
  reviewer looks if no AI reading saw that number, or if it breaks the officer's total and another AI reading fits. It is 5 for a number someone marked as wrong.
- **No candidate's name on a question** to volunteers or reviewers: it could sway them. Typing a number needs no reason.
- **Volunteers have only minutes.** Ask them where AI had trouble, never about a number that every reading saw alike.
  Never about the registered voters: we have IEBC's list, so that figure holds no form back.
  Practice questions are 1 to 5 for each person, hidden among the real ones.
- **A scan that is cut off** in the middle of the votes: AI may settle what it reads whole and what adds up. Every doubt about
  those numbers goes to a reviewer, never to volunteers, who would type the digits that are left. The form page says so.
- **Nobody confirms their own answer,** the owner included. Never fill in a decision for a person.
- **The officer's remarks** are saved word for word with each form. They never settle a vote, and stay hidden while a
  number of that form is in doubt.
- **Live updates have no off switch.**
- **A report never removes votes.** They stay counted, marked under review.
- **Helpers have no accounts** and give no personal details. Only reviewers and
  admins sign in.
- **The public cannot upload forms.** Only the scraper's service account can.
- **Three queues only:** `preprocess`, `first_pass`, `second_pass`. Work for
  people is a database table.
- **No version prefixes, legacy support or migrations before launch.** Change
  the schema and rebuild the local database.
- **Public text says "AI"**, not model names.
- **Be polite to IEBC's site:** one connection, at most one request every two
  seconds, and never work around a bot check.

## Core rules

These favour caution over speed. For trivial tasks, use judgment.

### 1. Think before coding

- State your assumptions. If uncertain, ask.
- If there are several readings of a request, present them.
- If a simpler approach exists, say so.

### 2. Simplicity first

Write the minimum code that solves the problem.

- No features beyond what was asked, and no abstractions for single use.
- No configurability that was not requested.
- No handling for impossible situations.
- If you write 200 lines and it could be 50, rewrite it.

### 3. Surgical changes

- Every changed line should trace to the request.
- Match the existing style. Do not improve nearby code in passing.
- Remove what your change made unused. Mention other dead code; do not delete it.

### 4. Work towards a check

Decide how you will know it works, then loop until it does. Prefer running the
real thing: the stack, a real form, the page in a browser.

- "Fix the bug": reproduce it, fix it, show the same run passing.
- "Add validation": feed it the bad input and watch it refuse.

## Tests

**Decision rule:** could a bug here silently publish a wrong result? Test it.
Would it fail loudly? Do not.

- **Test:** settling and counting votes, checks on readings, comparing derived
  forms, replaced forms, X and helper rules, sign-in and permissions, hidden
  numbers, the audit chain, stored originals, public replies.
- **Do not test:** plumbing, small helpers, mock calls, or libraries.
- Coverage is not a goal.
- Tests use real Postgres and storage. AI calls are always faked, so tests cost
  nothing.

```
docker compose up -d db s3
TEST_DB=test_yours uv run pytest
uv run ruff check .
uv run mypy app
```

Accuracy claims need forms that were never used for tuning, checked by people.
Always give the number of forms behind a figure.

## Comments

Only for intent that is not obvious, or tricky cases. Do not describe what the
code does, or what changed.

## Communication

Say what you are going to do before doing it. Ask before anything risky or hard
to undo. Be brief and use plain words.

## Verification and completion

Bug fixes need a regression test where the decision rule above calls for one.
Never trust a commit message or another agent's report: check the code or run it.
Report what changed, the exact checks and their results, what was not checked and
why, and remaining risks. A skipped check is not a pass.

An independent agent reviews each substantial change as an adversary. Verify its
findings before acting on them; reviewers are wrong too.

## Changes people can see

Look at every changed page before calling it done: 360, 768 and 1280 pixels wide,
light and dark. Check for clipped or overlapping text, sideways scrolling, poor
contrast and empty states. Use made-up data. Never commit screenshots.

## Working together

Check `git status` first. Keep other people's uncommitted changes: never reset,
overwrite or stage unrelated work. When several agents work at once, give each its
own files.

## Secrets and files

- Secrets live in `.env` only. Never print, log or commit them.
- Never commit form photos or PDFs. They are large, and storage holds them.
- This repository is public. Leave out personal names, emails and private links.

## File size

No file over **250 lines**, tests, styles and SQL included. Split it by what it does,
never by squeezing lines together. Only lock files and map data are exempt. CI fails on
it in the lint step; check with `ops/check_lines.sh`.

## Git

- Work goes to `main` until launch. Commit and push each finished, checked piece.
- Commit as `OurTally <noreply@ourtally.invalid>`. Never use a personal email.
- **No agent signatures:** no `Co-Authored-By`, session links or "generated with".
- Use [Conventional Commits](https://www.conventionalcommits.org/):
  `type(scope): subject`
  - Types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `perf`, `style`,
    `build`, `ci`
  - Subject up to 50 characters, imperative, no full stop
  - The body says why, wrapped at 72 characters

## Keep this current

Change a command, path, setting or rule, and update the file that describes it in
the same commit. `AGENTS.md` owns the rules; `CLAUDE.md` contains only `@AGENTS.md`.

## Design rules (from the owner)
Read these before touching any page. Check every one before you report.
- One main thing per screen. Everything else is a tap away. If a person must search for what to do, it is wrong.
- Design for a cheap phone first. Text at least 18 px, buttons at least 52 px tall, the photo of a number large.
- Few words. Under 25 on the first view of a help screen. Say a thing once per page, never on every row.
- Plain words a volunteer would say. No slogans, no filler, nothing that sounds written by AI.
- No stock look: no grids of rounded cards, badges everywhere, gradients or tiny grey capitals.
- Colours represent Kenya (black, red, green, white) and IEBC (leaf green). Colours only: never copy IEBC's logo, seal or layout. The map shows who leads in each race in the colour of the party, always with a key in words. Independent candidates are grey. Never on a question for volunteers or reviewers.
- Count forms, not stations: "21 of 36 forms tallied". Use the words IEBC uses, because people know them: "Find your polling station", "Polling stations in Chewani", "registered voters", "valid votes". Always "polling station" in full.
- "Tallied" means the votes on the form are in our tally, whether AI or volunteers read it. AI can make mistakes; volunteers correct them. Do not show how many volunteers confirmed. "Waiting to be tallied" means we have the form but its votes are not in the tally yet (AI is still reading it, or volunteers must settle a number); never "Waiting for people"; "outstanding" means we do not have the form (`missing` in the API); never write "missing" for it. Never "checked" or "verified".
- One "Votes" column. Never two totals side by side.
- Explanations live on one page, the FAQ (`/faq`), linked in the menu and at the bottom of every page. Other pages do not explain words.
- In progress bars, filled means tallied and empty means waiting or outstanding. It must be clear without colour.
- The headline is "{first name} leads by {n} votes" ("Sammy leads by 25,412 votes"), with first and last names beside the two big numbers, and how much is tallied. Full names stand only in "All candidates" and on form pages. If candidates for the same seat share the first name, use the last name; if that is shared too, first and last name. Never say or hint that someone has won. For parties it is "Leads in" and "Behind in" so many seats, with independent candidates on one line, and beside it in how many seats votes are tallied.
- Look at your screens at 360 px as a first-time visitor would, before you call them done.
- People know the name of the place where they vote (often a school, not always: never write "school name"), their ward and their county. They do not know station codes: never ask for one or show one on a public page. Codes belong in the downloads only.
- The photo of a number is a small box with only that number, like a captcha, shown large. If the number is outside its box, show the whole row.
- On a form page, keep the candidates and the totals in two separate sections.
- Progress is a plain bar with words beside it. No symbols people must learn first.
- Turnout grows as forms are tallied: "Turnout: 49%", from the votes and the registered voters of the same forms. Never divide by voters whose form is not in yet.
- Humanize big numbers in headlines, from 100,000 up: "200K", "4.52M". Never round up, never write "about". Smaller numbers, tables and downloads are exact. Two different totals never look the same.
- Our working copy of a photo is "normalized", never just "straightened". Always link to the original beside it.
- Helping should feel like a game: a short reward after each number, bigger at milestones. It is the same for every answer, so it never hints whether one was right. No points for speed and no accuracy score. 50 levels, fast at first and slower later, points that keep counting, and a "Volunteer leaderboard" that shows only people who chose a name for it. Public pages say "volunteers", never "helpers".
- Never write "so far". Cut every word that adds nothing: "currently", "please", "simply", "just". Read each sentence aloud with real numbers in it before keeping it. Our total is "the tally", not "the count".
- Two menus stand first on every page: Election, with the next general election, the one before it and the by-elections, then Results, with the seats. Parties, of a general election, follows them. The choice stands in the address and in the links of every page (`app/menu.py`). The path at the top of a page of results, a form or a polling station starts with the election and the seat. Without a seat, Results opens at President, or at the first seat of a by-election.
- Links to other websites open in a new tab. `h()` in `web/js/common.js` does it; write it yourself in plain HTML.
