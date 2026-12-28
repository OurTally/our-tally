#!/bin/sh
# Every commit about to be pushed uses the project's address.
base=$(git rev-parse -q --verify '@{upstream}' 2>/dev/null)
bad=$(git log --format='%h %ae %ce' ${base:+"$base.."}HEAD | awk '$2!="noreply@ourtally.invalid" || $3!="noreply@ourtally.invalid" {print $1}')
[ -z "$bad" ] || { echo "Not committed with the project's address:"; echo "$bad"; exit 1; }
