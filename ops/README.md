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
  read. Leave the storage empty and it works without photos, or give it a key that can only read. While
  its database has no elections, it loads them from `seed/setup.zip` in that storage: areas, seats, candidates and polling
  stations, no forms or votes (`app/seed.py`). Until there is an admin, it writes a link for the first one in
  its log on Render. That admin switches on the scraper's account and gets its secret, under Settings (`app/first_start.py`).
  Make `setup.zip` with `python -m app.seed save FILE`, next to a full database. The site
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
