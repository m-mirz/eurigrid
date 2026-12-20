#!/usr/bin/env bash
# Packs the eGon2035 tables in data/ (from fetch_egon.py) as egon2035.tar.gz and
# publishes them as the release the CI setup downloads. The archive is the same for
# the same files; after a new one, put its SHA-256 into .github/actions/setup/action.yml.
#   ./release_egon.sh            # pack only, into out/
#   ./release_egon.sh publish    # pack and publish (or replace) the release asset
set -euo pipefail
cd "$(dirname "$0")"
TAG=egon2035-data
FILES=(bus.json generator.json line.json link.json load.json storage.json transformer.json
       generator_timeseries.npz load_timeseries.npz)
mkdir -p out
tar --sort=name --mtime=2026-12-05 --owner=0 --group=0 --numeric-owner -C data -cf - "${FILES[@]}" \
  | gzip -9n > out/egon2035.tar.gz
sha256sum out/egon2035.tar.gz
[ "${1:-}" = publish ] || exit 0
notes="The eGon2035 eTraGo tables (scenario eGon2035) from the Open Energy Platform, as
fetch_egon.py downloads them, for the builds in CI. Data from the open_eGo project's
eGon-data pipeline, built from OpenStreetMap: © OpenStreetMap contributors, licensed under
the Open Database License (ODbL) 1.0, https://opendatacommons.org/licenses/odbl/.
Source: https://openenergyplatform.org, https://zenodo.org/records/8376714"
if gh release view "$TAG" >/dev/null 2>&1; then
  gh release upload "$TAG" out/egon2035.tar.gz --clobber
else
  gh release create "$TAG" out/egon2035.tar.gz --prerelease --latest=false \
    --title "eGon2035 data for CI" --notes "$notes"
fi
