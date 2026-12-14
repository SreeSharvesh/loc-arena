#!/bin/sh
# The ast-grep rules in the gates: each rule has its cases and they pass, no ignore silences every rule on its
# line (ast-grep cannot see one, as a bare ignore silences the rule that would catch it), then the scan.
set -eu
for rule in ast-grep/rules/*.yml; do
  name=$(basename "$rule" .yml)
  if [ ! -f "ast-grep/tests/$name-test.yml" ]; then
    echo "ast-grep rule $name has no cases: add ast-grep/tests/$name-test.yml with a passing and a failing case"
    exit 1
  fi
done
if ! cases=$(uv run ast-grep test --skip-snapshot-tests 2>&1); then
  echo "$cases"
  exit 1
fi
if git grep -nE '#[[:space:]]*ast-grep-ignore[[:space:]]*($|[^:[:space:]])' -- '*.py'; then
  echo "A bare ast-grep-ignore silences every rule on its line. Name the rule: # ast-grep-ignore: <rule> - <reason>"
  exit 1
fi
uv run ast-grep scan --error=unused-suppression
