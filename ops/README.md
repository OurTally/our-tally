# Running OurTally

Commands run in the project folder, on the machine that runs the stack.

## Run

```
docker compose up -d
docker compose run --rm setup python -m app.service_accounts create scraper   # needs the owner's rights
docker compose exec api python -m app.staff_cli invite HANDLE admin
```

`setup` runs first on every start, as the owner of the database. It makes the tables once, and each time sets the
password and rights of `ourtally_app`, the login the API and workers use. Its rights are in `db/grants.sql`: it can add
to the audit log, readings, sightings and corrections, but never change or remove them. A new table needs a line there.

## Run on Render

In Render choose New > Blueprint and this repository. A single web service made by hand has no database and stops at once.
There are two files:

- `render.yaml`, free: the website and a small database, to show the pages. No workers, so no forms are
  read. Leave the storage empty and it works without photos, or give it a key that can only read. The site
  sleeps after 15 minutes without visitors and takes about a minute to wake up. **The database ends after 30 days**, has no
  backups and no shell, so never tally an election there.
- `ops/render-paid.yaml`, about $100 a month at the prices of December 2026: everything. Give it as the path of the Blueprint.

Render asks for:

| Setting | Value |
| --- | --- |
| `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | storage for the forms, such as Cloudflare R2: free up to 10 GB, a bill above that. Render has none |
| `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET` | from Cloudflare Turnstile, for the address of the website. Without them it does not start |
| `OPENROUTER_API_KEY` | paid only: AI reading. Empty: forms wait |
| `ALERT_WEBHOOK` | paid only: where alerts go. May stay empty |

Everyone can open a website on Render. With your own domain, add `SITE_URL`: passkeys work on exactly one address.

On the paid plans:

- `ourtally-watch` sets up the database before each deploy. The others restart until it has done so the first time.
- Service accounts need the owner's rights. In the shell of `ourtally-watch`:
  `DATABASE_URL="$OWNER_DATABASE_URL" python -m app.service_accounts create scraper`. The first admin, in the shell of
  `ourtally`: `python -m app.staff_cli invite HANDLE admin`.
- `ops/backup.sh` does not work there: use the backups of Render's database.
- Render cannot cut `ourtally-preprocess`, which opens untrusted files, off from the internet as `compose.yaml` does.

## Pages and API apart

`frontend/` puts the pages on Cloudflare Workers and leaves the API where it is. Visitors know one address, the Worker's:
volunteers, reviewers and passkeys work on exactly one. The scraper may go on using the address of the API.

- **From Cloudflare:** the fixed pages (FAQ, Help and so on) and all of `web/`. They open while the API sleeps.
- **From the API, through the Worker:** the rest, also results pages, live results and uploads. What the API calls public and
  good for some seconds (`Cache-Control: public, max-age=5`), Cloudflare keeps that long for everyone near one of its data centers. So a public reply must
  never depend on who asks.

1. Give the API `SITE_URL`, the address of the Worker, and `PROXY_SECRET`, from `openssl rand -hex 32`. Only with that secret
   does it believe the Worker about who a visitor is; else all visitors would share one limit. Add the address to the Turnstile widget.
2. Set `API` in `frontend/wrangler.jsonc`.
3. Build with the same `SITE_URL`, `TURNSTILE_SITE_KEY` and `SEARCH_ON` as the API, and deploy, after every change in `web/` or to these settings:

```
LOCAL=true SITE_URL=https://... TURNSTILE_SITE_KEY=... uv run python -m app.build_site frontend/dist
cd frontend; npx wrangler deploy; npx wrangler secret put PROXY_SECRET     # the secret only the first time
uv run python check.py https://THE-WORKER https://THE-API                  # only reads. Must end with OK
```

Deploy the API first: files that the Worker does not have, such as those of a newer page, are asked there. The free plan
allows 100,000 requests a day through the Worker; files in `web/` do not count. To try it here, put `PROXY_SECRET=...` in
`frontend/.dev.vars` and run `npx wrangler dev --var API:http://127.0.0.1:58000`.

## The first test numbers

Volunteers' answers count only after they get some test numbers right. At first no number is proved yet, so two staff each
read the same forms of an earlier, closed election, without looking at each other's numbers. Where both read the same,
write a line in a CSV: `sha256,field,value,mark,checked_by,also_checked_by`. Then:

    docker compose exec -T api python -m app.checked_numbers load - < numbers.csv

One bad line refuses the whole file and says why. Keep the file private: it holds the answers of the test.

## Set in production

In `.env`, readable only by the account that runs the stack:

| Setting | Value |
| --- | --- |
| `LOCAL` | leave it out. `true` is only for your own computer: it also starts with well-known secrets |
| `DB_OWNER_PASSWORD`, `APP_DB_PASSWORD` | two different ones, each from `openssl rand -hex 32` |
| `SECRET_KEY` | another one. Keep a copy: without it, no phone or visit is recognised after a restore |
| `SITE_URL` | the public https address |
| `PROXY_SECRET` | only with the pages on Cloudflare, see above |
| `SEARCH_ON` | `true` lets search engines show the results pages. Leave it out until launch |
| `S3_ENDPOINT`, `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | the main storage |
| `VAPID_PRIVATE_KEY` | signs the messages that invite helpers. Empty: none are sent |
| `ALERT_WEBHOOK` | the https address that alerts go to |
| `OPENROUTER_API_KEY`, `TURNSTILE_SECRET`, `TURNSTILE_SITE_KEY` | from those services |

- The owner's password only takes effect when the database is first made. Later, change it in the database as well
  (`ALTER ROLE ourtally PASSWORD ...`). To change the app's password, change `.env` and run `docker compose up -d`.
- Lock `originals/` in both storage places against changes and deletion (R2: bucket locks). The app's storage key can
  otherwise overwrite photos. That would be noticed, and the backup would still have them.

## Back up

Make a key pair once, on another computer. The server gets only the public half, so it cannot read its own backups.
**Without the private half, no backup can be opened:** keep it in two safe places.

```
gpg --quick-generate-key ourtally-backup
gpg --armor --export ourtally-backup > backup.pub.asc
```

Put these in a file outside this folder, such as `/etc/ourtally-backup.env`, readable only by you. The bucket must exist,
in another account than the main storage:

```
BACKUP_PUBLIC_KEY=/etc/ourtally-backup.pub.asc
BACKUP_S3_ENDPOINT=
BACKUP_S3_BUCKET=
BACKUP_S3_REGION=auto
BACKUP_S3_ACCESS_KEY=
BACKUP_S3_SECRET_KEY=
```

Then every day, and every hour during an election:

```
set -a; . /etc/ourtally-backup.env; set +a; ops/backup.sh
```

It sends an encrypted dump of the database and every file the second place does not have yet, and never deletes there.
Only a backup that arrived whole is recorded; we are alerted when the last one is more than 26 hours old.

## Restore

On a machine with the private key in gpg, the same settings as above, and a new, empty stack:

```
docker compose up -d --wait db s3
ops/restore.sh                 # the newest backup, or: ops/restore.sh db/NAME
docker compose up -d
```

It refuses a damaged file or a database that already has tables, and ends with the check below. Practise it before each
election.

## Verify

```
docker compose run --rm setup python -m ops.verify
```

It works out the hash of every audit row again, and reads every original. The last line it prints names the newest audit
row. Keep that line somewhere the server cannot reach: `--expect SEQ_HASH` later proves the log was not cut short or
written again. Each backup carries that row in its name, and `restore.sh` checks it.
