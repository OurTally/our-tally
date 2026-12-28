#!/bin/sh
# Conventional Commits, a short subject, and no agent signatures.
subject=$(head -1 "$1")
echo "$subject" | grep -qE '^(feat|fix|docs|refactor|test|chore|perf|style|build|ci)(\([a-z0-9-]+\))?!?: [^ ].*[^.]$' ||
  { echo "Write the subject as: type(scope): subject, with no full stop"; exit 1; }
[ "${#subject}" -le 72 ] || { echo "The subject is longer than 72 characters."; exit 1; }
if grep -qiE '^(co-authored-by|claude-session)|generated with|claude\.(ai|com)' "$1"; then
  echo "Leave out agent signatures and session links."; exit 1
fi
