# eurigrid

Power flow cases of the European grid built from open data, as CGMES 3.0 for
[cimlens](https://github.com/m-mirz/cimlens) and other CIM tools.

The first case is Germany's 220/380 kV grid with its neighbours as aggregated
nodes, one hour, solved AC power flow included (SV profile). With `--austria`,
Austria's 220/380 kV grid from OpenStreetMap takes the place of its
aggregated nodes.

## Build

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python fetch_egon.py          # ~300 MB into data/, a few minutes
./run_all.sh de_ehv --min-kv 220        # out/de_ehv.m and out/de_ehv_cgmes/*.xml

.venv/bin/python fetch_austria.py       # OSM grid, power plants, places
./run_all.sh de_at --min-kv 220 --austria
```

`run_all.sh` needs `cimox` from [cimoxide](https://github.com/m-mirz/cimoxide)
(`../cimoxide/target/release/cimox`, or set `CIMOX`).

| Step | Script | What it does |
|---|---|---|
| fetch | `fetch_egon.py` | eGon2035 eTraGo tables from the Open Energy Platform: buses, lines, transformers, generators, gas links, loads, and the load and renewable time series of the AC network |
| build | `build_case.py` | picks an hour (`--hour`, default the median load), dispatches, folds levels below `--min-kv`, solves with pandapower, writes MATPOWER |
| Austria | `austria.py` | Austria's buses, lines and transformers from PyPSA-Eur's OSM network; plants from powerplantmatching; load and rooftop solar by population (GeoNames); joined to Germany by the OSM border lines |
| convert | `cimox convert` | MATPOWER to CGMES EQ, SSH, TP, SV |
| locate | `add_gl.py` | GL profile: each substation at its bus's coordinates |

## Simplifications

- The grid is eGon2035's: today's grid with the planned lines of the network
  development plan; German wind and PV are scaled to about today's capacity
  (`DE_CAPACITY_TODAY`, approximate).
- Renewables run at their availability for the hour; all other generation
  covers the rest pro rata to capacity, with 0.4 % on top for the losses, so
  the slack takes little. Each foreign country is balanced on its own, at one
  node per voltage level; Luxembourg, without generation, is supplied from
  Germany. HVDC links are left out.
- Loads at cos φ 0.97. Buses with at least 100 MW of controllable generation
  hold 1.03 p.u.; reactive limits ±50 % of that capacity.
- Transformer reactance u_k on the transformer rating (eGon stores u_k / s_nom).
- With `--min-kv 220`, each 110 kV area's loads and generation move to the
  220/380 kV side of its transformers, split by transformer rating.
- Buses of one voltage that a line shorter than 0.5 km links (its ends that
  close too) are one bus: OSM draws a substation as several buses with short
  stubs. `--join-km` sets the distance, 0 turns it off.
- Lines through pass-through buses (no load, generator or transformer, lines
  to exactly two other buses) are joined, circuit by circuit; where the
  circuit counts differ, the series of the two parallel groups as
  min(n, m) equal circuits. `--keep-pass-through` keeps them.
- Together, on the 220/380 kV case: 2,896 buses and 5,713 lines become 897
  and 1,721; each step moves voltages by at most 0.002 p.u. and angles by
  0.5°.

## Austria (`--austria`)

- Grid: PyPSA-Eur's prebuilt OSM network (Xiong et al. 2025, version 0.7);
  400 kV taken as 380 kV; each line's circuits as lines of their own;
  transformers at u_k = 12 % on their rating.
- Only the German border is modelled: the 8 OSM lines to Germany, each
  joined to the nearest eGon bus of its voltage; the 12 lines to Austria's
  other neighbours are left out, so Austria balances on its own.
- Load: eGon's for the hour, scaled to today's yearly mean (about 7.3 GW),
  spread by the population of the places nearest each bus.
- Generation: power plants in operation from powerplantmatching, at their
  nearest bus; 7 GW of rooftop solar spread like the load (approximate).

## Data and licences

The code is under the Apache License 2.0. The grid data comes from the
[open_eGo](https://openenergyplatform.org) project's eGon-data pipeline, built
from OpenStreetMap: cases built from it are derived databases under the
[ODbL](https://opendatacommons.org/licenses/odbl/) (© OpenStreetMap
contributors), which is why `data/` and `out/` are not in this repository.
The Austrian case also uses PyPSA-Eur's OSM network (ODbL), powerplantmatching
and GeoNames (CC BY 4.0).
