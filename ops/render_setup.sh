#!/bin/sh
# Before each deploy on Render: app.setup as the owner of the database. See ops/render-paid.yaml, and render_free.sh.
set -eu
DATABASE_URL="$OWNER_DATABASE_URL" APP_DB_USER="$PGUSER" APP_DB_PASSWORD="$PGPASSWORD" exec python -m app.setup
