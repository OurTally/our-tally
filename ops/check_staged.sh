#!/bin/sh
# Nothing secret and no form photos may be committed: this repository is public.
bad=0
files=$(git diff --cached --name-only --diff-filter=ACMR | grep -vE '^web/(share(-1|/level-[0-9]+)\.png|parties/[0-9]{3,4}(-2022)?\.webp)$')  # our own drawings, and the symbols of parties
if echo "$files" | grep -E '(^|/)\.env$|\.(pdf|jpe?g|png|webp|heic|tiff?|pem|key)$'; then
  echo "These files must not be committed: secrets, photos or PDFs."; bad=1
fi
found=$(git diff --cached -U0 | grep -E '^\+' |
  grep -nE 'sk-(or|ant|proj)-[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY|[A-Za-z0-9._%+-]+@(gmail|yahoo|outlook|hotmail|icloud)\.com' | cut -c1-20)
if [ -n "$found" ]; then
  echo "This looks like a key or a personal email address:"; echo "$found"; bad=1
fi
exit $bad
