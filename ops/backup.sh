#!/usr/bin/env bash
# Copy the database, encrypted, and all stored files to a second place. Settings: ops/README.md.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${BACKUP_PUBLIC_KEY:?the gpg public key file to encrypt with}"

copies() {
  docker compose run --rm --no-deps -T -e BACKUP_S3_ENDPOINT -e BACKUP_S3_BUCKET -e BACKUP_S3_REGION \
    -e BACKUP_S3_ACCESS_KEY -e BACKUP_S3_SECRET_KEY setup python -m ops.copies "$@"
}

umask 077
dump=$(mktemp)
trap 'rm -f "$dump"' EXIT

# Read before the dump starts, so the dump must contain this row. The name carries it to restore.sh.
newest=$(docker compose exec -T db psql -U ourtally -d ourtally -Atc \
  "SELECT seq || '_' || hash FROM audit_log ORDER BY seq DESC LIMIT 1" </dev/null)
name="db/$(date -u +%Y%m%dT%H%M%SZ)_${newest:-0_$(printf '0%.0s' {1..64})}.dump.gpg"

# Only the encrypted form touches the disk, and nothing is sent unless the whole dump worked.
docker compose exec -T db pg_dump -U ourtally -Fc ourtally </dev/null |
  gpg --batch --yes --trust-model always --recipient-file "$BACKUP_PUBLIC_KEY" --encrypt --output "$dump"
copies save "$name" <"$dump"
copies fetch "$name" </dev/null | cmp - "$dump" # what arrived is what was sent
# After the dump, so every file the dump names is copied.
copies out </dev/null
# Only now is it a backup. app/health.py raises an alarm when this is older than 26 hours.
docker compose exec -T db psql -U ourtally -d ourtally -v ON_ERROR_STOP=1 -qc \
  "INSERT INTO settings (key, value) VALUES ('last_backup', to_jsonb(now()))
   ON CONFLICT (key) DO UPDATE SET value = excluded.value, changed_at = now()" </dev/null
echo "backup done: $name"
