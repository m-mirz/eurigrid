#!/usr/bin/env bash
# Zip a built case's IGMs, boundary and common files with the notice its licence asks for, for a release:
#   ./release_case.sh de_eu europe   ->  out/eurigrid-europe-cgmes.zip
set -euo pipefail
case_name=$1
label=$2
dir=out/${case_name}_igm
zip_path=out/eurigrid-${label}-cgmes.zip
commit=$(git rev-parse --short HEAD)

notice=$(mktemp -d)/NOTICE.md
cat > "$notice" <<EOF
# eurigrid ${label} case, CGMES 3.0

Built by eurigrid (https://github.com/m-mirz/eurigrid) at commit ${commit},
as the TSOs exchange their models: one IGM per country (EQ, SSH, TP, SV with
the solved AC power flow, GL), in a folder of its own; one boundary file per
border (boundary/); base voltages, regions and limit types (common/). Each IGM
solves on its own; all of them, with the boundary and common files, merge to
the whole case. See the README there for what the case is and how it is
simplified.

## Licence

This case is a derived database under the Open Database License (ODbL)
1.0: https://opendatacommons.org/licenses/odbl/1-0/. You may share and
adapt it, with attribution, and a database adapted from it shared in
public must be under the ODbL too.

It contains information from OpenStreetMap, © OpenStreetMap contributors,
available under the ODbL, by way of:

- the open_eGo project's eGon-data (eGon2035), Open Energy Platform, ODbL;
- PyPSA-Eur's prebuilt OSM network (Xiong et al. 2025, Zenodo 18619025), ODbL.

It also uses powerplantmatching (PyPSA) and GeoNames (CC BY 4.0,
https://www.geonames.org).
EOF

rm -f "$zip_path"
zip_abs=$(realpath "$zip_path")
(cd "$dir" && zip -q -9 -r "$zip_abs" . -i '*.xml')
zip -q -9 -j "$zip_path" "$notice"
echo "$zip_path: $(du -h "$zip_path" | cut -f1)"
