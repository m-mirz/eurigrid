#!/usr/bin/env bash
# Validate a built case's IGMs, boundary and common files together with cimox, list the findings by
# rule, and fail on any violation: ./validate_case.sh de_eu
# The validator's list of country codes lacks Bosnia's and Kosovo's: those two rules are left out.
set -euo pipefail
CIMOX=${CIMOX:-../cimoxide/target/release/cimox}
silence=eqbdu:BoundaryPoint.fromEndIsoCode-valueValidity,eqbdu:BoundaryPoint.toEndIsoCode-valueValidity
findings=$(mktemp)
trap 'rm -f "$findings"' EXIT
find "out/${1}_igm" -name '*.xml' -print0 |
  xargs -0 -x -n 1000 "$CIMOX" validate --silence "$silence" --format json > "$findings"
jq -r '[.. | objects | select(.rule_id?)] | group_by(.severity + .rule_id)[]
       | "\(length) \(.[0].severity) \(.[0].rule_id): \(.[0].message)"' "$findings"
jq -e '[.. | objects | select(.severity? == "sh:Violation")] | length == 0' "$findings" > /dev/null ||
  { echo "violations in out/${1}_igm" >&2; exit 1; }
