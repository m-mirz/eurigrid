"""Download the eGon2035 eTraGo grid tables from the Open Energy Platform.

Writes one JSON file per table to data/. Static tables are fetched whole
(except geometry columns); time series only for AC loads and generators.
"""
import json
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from pathlib import Path

BASE = "https://openenergyplatform.org/api/v0/schema/data/tables"
SCN = "eGon2035"
OUT = Path(__file__).parent / "data"

# OEP table ids as used by eTraGo (etrago/tools/io.py)
TABLES = {
    "bus": "edut_00_056",
    "generator": "edut_00_060",
    "line": "edut_00_063",
    "link": "edut_00_065",
    "load": "edut_00_067",
    "storage": "edut_00_069",
    "transformer": "edut_00_074",
}
TIMESERIES = {
    "load_timeseries": ("edut_00_068", ["load_id", "temp_id", "p_set"]),
    "generator_timeseries": ("edut_00_061", ["generator_id", "temp_id", "p_max_pu"]),
}
DROP = {"geom", "topo"}
PAGE = 20000
TS_CHUNK = 100


def get(table, params, page_size=PAGE, keep=lambda page: page):
    rows, offset = [], 0
    while True:
        q = "&".join(params + ["orderby=id", f"limit={page_size}", f"offset={offset}"])
        url = f"{BASE}/{table}/rows/?{q}"
        with urllib.request.urlopen(url, timeout=600) as r:
            page = json.load(r)
        if isinstance(page, dict):
            raise RuntimeError(f"{url}: {page}")
        rows += keep(page)
        print(f"  {table} offset {offset}: {len(page)}", file=sys.stderr)
        if len(page) < page_size:
            return rows
        offset += page_size


def main():
    OUT.mkdir(exist_ok=True)
    for name, table in TABLES.items():
        dest = OUT / f"{name}.json"
        if dest.exists():
            continue
        rows = get(table, [f"where=scn_name={SCN}"])
        rows = [{k: v for k, v in r.items() if k not in DROP} for r in rows]
        assert len({r["id"] for r in rows}) == len(rows), f"{name}: duplicate rows"
        dest.write_text(json.dumps(rows))
        print(f"{name}: {len(rows)}")
    # Time series, stored as float32 arrays (rows: component id, cols: hour),
    # only for components on AC buses; fetched in id ranges, in parallel
    bus = json.loads((OUT / "bus.json").read_text())
    ac = {b["bus_id"] for b in bus if b["carrier"] == "AC"}
    for name, (table, cols) in TIMESERIES.items():
        dest = OUT / f"{name}.npz"
        if dest.exists():
            continue
        id_col, value_col = cols[0], cols[2]
        static = json.loads((OUT / f"{name.split('_')[0]}.json").read_text())
        want = sorted(r[id_col] for r in static if r["bus"] in ac)
        chunks = [want[i:i + TS_CHUNK] for i in range(0, len(want), TS_CHUNK)]

        def fetch(chunk):
            params = [f"where=scn_name={SCN}", f"where={id_col}%3E={chunk[0]}",
                      f"where={id_col}%3C={chunk[-1]}"] + [f"column={c}" for c in cols]
            wanted = set(chunk)
            return get(table, params, 100000, keep=lambda page: [
                (r[id_col], np.array(r[value_col], dtype=np.float32))
                for r in page if r[value_col] is not None and r[id_col] in wanted
            ])

        rows = []
        with ThreadPoolExecutor(8) as pool:
            for part in pool.map(fetch, chunks):
                rows += part
        ids = np.array([i for i, _ in rows])
        assert len(set(ids)) == len(ids), f"{name}: duplicate rows"
        values = np.stack([v for _, v in rows])
        np.savez_compressed(dest, ids=ids, values=values)
        print(f"{name}: {values.shape} of {len(want)} wanted")

if __name__ == "__main__":
    main()
