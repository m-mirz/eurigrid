#!/bin/sh
# Build, solve, convert, locate, add dynamics and split one case into IGMs: ./run_all.sh <name> [build_case.py args]
# Into out/, or $EURIGRID_OUT.
set -e
cd "$(dirname "$0")"
name=$1; shift
out=${EURIGRID_OUT:-out}
export EURIGRID_OUT="$out"
CIMOX=${CIMOX:-../cimoxide/target/release/cimox}
.venv/bin/python build_case.py --name "$name" "$@"
rm -rf "$out/${name}_cgmes"
"$CIMOX" convert "$out/$name.m" --out "$out/${name}_cgmes/"
.venv/bin/python dc_injections.py "$out/${name}_cgmes" "$out/${name}_meta.json"
.venv/bin/python add_gl.py "$out/${name}_cgmes/${name}_EQ.xml" "$out/${name}_buses.csv"
.venv/bin/python add_dy.py "$out/${name}_cgmes"
.venv/bin/python split_igms.py "$out/${name}_cgmes" "$out/${name}_buses.csv" "$out/${name}_meta.json"
