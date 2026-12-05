#!/bin/sh
# Build, solve, convert and locate one case: ./run_all.sh <name> [build_case.py args]
set -e
cd "$(dirname "$0")"
name=$1; shift
CIMOX=${CIMOX:-../cimoxide/target/release/cimox}
.venv/bin/python build_case.py --name "$name" "$@"
rm -rf "out/${name}_cgmes"
"$CIMOX" convert "out/$name.m" --out "out/${name}_cgmes/"
.venv/bin/python add_gl.py "out/${name}_cgmes/${name}_EQ.xml" "out/${name}_buses.csv"
