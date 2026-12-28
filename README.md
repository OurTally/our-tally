# our-tally

An independent, crowd-checked tally of the public results forms from Kenya's elections. **Not official**, and not linked to IEBC, any party or any media house.

Early work: nothing here is ready to rely on yet.

```
cp .env.example .env      # add an OpenRouter key
docker compose up -d      # Postgres, S3 storage, API and workers
```

The API is then on http://127.0.0.1:58000. Start with [CONTRACT.md](CONTRACT.md) and [db/schema](db/schema).

## Which AI reads the forms

`FIRST_PASS_MODELS` (two) and `SECOND_PASS_MODELS` in `.env` name the models. Without them, the workers use the ones in the code. Restart the workers after a change: `docker compose up -d`. A worker refuses to start with a model nobody tested, or with two first-pass models that share a host, unless that host made both.

By default all three models are made by OpenAI. Two models of one maker are more likely to make the same mistake than models of two makers, and then they agree on a wrong number. So the other safeguards matter more and must never be weakened: the sums and register checks, the comparison with the ward form (B), and the questions to people about every number that gave AI trouble. An admin can also order random checks of numbers that did not (`sample_forms`, 0 unless changed, for elections opened after the change). Only those can say how often two models agree on a wrong number.

To add a model, first test how well it reads real forms. Then add one line for it in [app/workers/openrouter.py](app/workers/openrouter.py), with its exact release, its host and the highest price, and put it in `TESTED`. The host is the company that made the model, such as OpenAI for GPT and Anthropic for Claude, never Bedrock, Azure, Vertex or another host. An answer from any other host is refused.

The models of the second pass are asked one after another, each only when the ones before it left something in doubt. In `.env`, `AI_FORM_LIMIT_USD` (0.30) is the most one polling station form may cost, and `AI_TABLE_LIMIT_USD` (2) the most for one long table, a B or C form. At the limit the form goes to people. An admin sets `ai_daily_limit_usd`, the most for a whole day. Before each call the worker sets aside the most it can cost, so the limit for a form must be higher than what a form really costs. A call without an answer counts at its most for an hour, but one alone does not hold up the form, nor do those of another model. When a second one leaves no room to ask a stronger model again, the boxes in doubt go to people at once. A worker warns at start, and staff status shows (`ai_never_asked`), when a limit leaves no room for a model.

## Hard-to-read scans

`app/rescue.py` straightens scans and phone photos and makes faint pencil, coloured patterns, shadows and stains legible. It changes only tone, scale, rotation and perspective, so it cannot invent a digit. It never touches the original and never refuses a page:

```
uv run python -m app.rescue scans/ --out legible/
```

Each page gives a straight colour picture, a grey normalized one and a JSON record with the SHA-256 of the source, the settings, and `ok` or `review` with the reasons. A page to review also gets the original beside the results. `app/normalizer.py` says which setting to change when a page comes out badly. The first two models get such a grey picture beside the colour one when they could not agree, before a dearer model is asked.

## How fast the queues are emptied

A flood of forms waits in the queue, so that it overwhelms neither our computers nor the AI provider. In `.env`:

- `PREPROCESS_JOBS`, `FIRST_PASS_JOBS`, `SECOND_PASS_JOBS`: the most jobs at once in one worker. Each queue has its own, so a full one never holds up another.
- `PREPROCESS_PER_MINUTE`, `FIRST_PASS_PER_MINUTE`, `SECOND_PASS_PER_MINUTE`: the most jobs started in any 60 seconds, by all workers together.
- `AI_REQUESTS_PER_MINUTE`, `AI_TOKENS_PER_MINUTE`: the most sent to each AI model in any 60 seconds. One number for every model, or `model=number` with commas between. Tokens are counted before a call: the pictures, the question and the longest answer allowed.

Empty or 0 means no limit, and [.env.example](.env.example) shows what counts without a line. A worker refuses to start with a wrong value. To change a limit, change `.env` and run `docker compose up -d`: workers finish their forms first, and the new number then counts for all of them. The last worker started decides, so give all of them the same `.env`.

When the provider refuses requests (429) or fails (5xx) for more than one form, all workers wait as long as it asks, go on at half the speed, and speed up by a quarter each minute. No form loses a try or its place in the queue. Staff status shows this under `ai_models`, and for each queue what waits, what was started in the last minute and how long it takes to empty.

## Check the results yourself

Every 15 minutes a worker stores a complete set of the results of each open election: all totals, the numbers of every station form, the register and the change log. To make a set by hand:

```
docker compose exec api python -m app.snapshots ELECTION
```

[verify/](verify/README.md) holds a separate program that adds everything up again. It needs only Python and shares no code with this site:

```
python3 verify/verify.py http://127.0.0.1:58000/files/results/ELECTION
```
