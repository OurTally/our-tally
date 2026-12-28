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
| Data, and the rules the database enforces | `db/schema.sql` |
| Running it | `README.md`, `compose.yaml` |

A deeper `AGENTS.md`, if one is added, takes precedence in its folder.

## Project rules

These are the owner's decisions. Do not change them without asking.

- **Independent.** No affiliation with IEBC, any party or any media house. Use
  none of their branding, and say "not official" on public pages.
- **Forms are public.** Show them in full. Never hide or blur anything on them.
- **Blank is never zero.** Keep what was written, the value and the mark apart.
- **Never change a number to make sums agree.** Faults on the paper are flags.
- **Two different models must agree,** and the checks must pass, before an AI
  reading counts. Doubt goes to stronger models, then to people.
- **X people must agree.** X is a setting, never a number in code.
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
  numbers, the audit chain, stored originals, scraper parsing, public replies.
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

No source file over **450 lines**. Split it first. Lock files are exempt.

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
