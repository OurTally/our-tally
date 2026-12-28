#!/bin/sh
# No file over 250 lines. Lock files are exempt. Runs in CI and before each commit.
cd "$(dirname "$0")/.." || exit 1
git ls-files --cached --others --exclude-standard |
  grep -vE '(^|/)uv\.lock$|^web/data/|\.(woff2|png|jpg|svg|pdf)$' |
  while IFS= read -r f; do
    [ -f "$f" ] && n=$(wc -l < "$f") && [ "$n" -gt 250 ] && echo "$n lines, limit 250: $f"
  done | sort -rn > "${TMPDIR:-/tmp}/lines.$$"
cat "${TMPDIR:-/tmp}/lines.$$"
[ ! -s "${TMPDIR:-/tmp}/lines.$$" ]; code=$?
rm -f "${TMPDIR:-/tmp}/lines.$$"
exit $code
