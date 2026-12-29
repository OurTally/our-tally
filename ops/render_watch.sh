#!/bin/sh
# The same round as the `watch` service in compose.yaml, without the owner's address of the database.
unset OWNER_DATABASE_URL
trap 'exit 0' TERM
while sleep 60 & wait $!; do python -m app.watch; done
