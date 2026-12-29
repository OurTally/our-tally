#!/bin/sh
# The website on Render's free plan, which has no step before a deploy: set up the
# database, load the elections once (app/seed.py), then forget its owner and start.
set -eu
./ops/render_setup.sh
DATABASE_URL="$OWNER_DATABASE_URL" python -m app.seed
unset OWNER_DATABASE_URL
exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --no-access-log
