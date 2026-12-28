#!/usr/bin/env bash
# Restore a backup into an empty stack: ops/restore.sh [NAME]. Without a name, the newest. Settings: ops/README.md.
set -euo pipefail
cd "$(dirname "$0")/.."

copies() {
  docker compose run --rm --no-deps -T -e BACKUP_S3_ENDPOINT -e BACKUP_S3_BUCKET -e BACKUP_S3_REGION \
    -e BACKUP_S3_ACCESS_KEY -e BACKUP_S3_SECRET_KEY setup python -m ops.copies "$@"
}

tables=$(docker compose exec -T db psql -U ourtally -d ourtally -Atc \
  "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'" </dev/null)
if [ "$tables" != 0 ]; then
  echo "This database already has tables. Restore only into an empty stack." >&2
  exit 1
fi

umask 077
dump=$(mktemp)
trap 'rm -f "$dump"' EXIT
name=${1:-$(copies latest </dev/null)}
newest=$(basename "$name" .dump.gpg)
echo "restoring $name"
copies fetch "$name" </dev/null >"$dump"
gpg --batch --quiet --decrypt "$dump" >/dev/null # refuse a damaged file before anything is restored

# Rights are left out of the restore: setup makes the restricted login and gives it its rights.
gpg --batch --quiet --decrypt "$dump" |
  docker compose exec -T db pg_restore -U ourtally -d ourtally --no-owner --no-acl --exit-on-error --single-transaction
docker compose run --rm --no-deps -T setup </dev/null
copies back </dev/null
docker compose run --rm --no-deps -T setup python -m ops.verify --expect "${newest#*_}" </dev/null
echo "restore done"
