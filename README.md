# eurigrid

Power flow cases of the European grid built from open data, as CGMES 3.0 for
[cimlens](https://github.com/m-mirz/cimlens) and other CIM tools.

The first case is Germany's 220/380 kV grid with its neighbours as aggregated
nodes, one hour, solved AC power flow included (SV profile).

## Build

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python fetch_egon.py          # ~300 MB into data/, a few minutes
./run_all.sh de_ehv --min-kv 220        # out/de_ehv.m and out/de_ehv_cgmes/*.xml
```

`run_all.sh` needs `cimox` from [cimoxide](https://github.com/m-mirz/cimoxide)
(`../cimoxide/target/release/cimox`, or set `CIMOX`).

| Step | Script | What it does |
|---|---|---|
| fetch | `fetch_egon.py` | eGon2035 eTraGo tables from the Open Energy Platform: buses, lines, transformers, generators, gas links, loads, and the load and renewable time series of the AC network |
| build | `build_case.py` | picks an hour (`--hour`, default the median load), dispatches, folds levels below `--min-kv`, solves with pandapower, writes MATPOWER |
| convert | `cimox convert` | MATPOWER to CGMES EQ, SSH, TP, SV |
| locate | `add_gl.py` | GL profile: each substation at its bus's coordinates |

## Simplifications

- The grid is eGon2035's: today's grid with the planned lines of the network
  development plan; German wind and PV are scaled to about today's capacity
  (`DE_CAPACITY_TODAY`, approximate).
- Renewables run at their availability for the hour; all other generation
  covers the rest pro rata to capacity. Each foreign country is balanced on its
  own, at one node per voltage level; HVDC links are left out.
- Loads at cos φ 0.97. Buses with at least 100 MW of controllable generation
  hold 1.03 p.u.; reactive limits ±50 % of that capacity.
- Transformer reactance u_k on the transformer rating (eGon stores u_k / s_nom).
- With `--min-kv 220`, each 110 kV area's loads and generation move to the
  220/380 kV side of its transformers, split by transformer rating.

## Data and licences

The code is under the Apache License 2.0. The grid data comes from the
[open_eGo](https://openenergyplatform.org) project's eGon-data pipeline, built
from OpenStreetMap: cases built from it are derived databases under the
[ODbL](https://opendatacommons.org/licenses/odbl/) (© OpenStreetMap
contributors), which is why `data/` and `out/` are not in this repository.
