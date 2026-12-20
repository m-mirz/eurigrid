# eurigrid

Power flow cases of the European grid built from open data, as CGMES 3.0 for
[cimlens](https://github.com/m-mirz/cimlens) and other CIM tools.

The first case is Germany's 220/380 kV grid with its neighbours as aggregated
nodes, one hour, solved AC power flow included (SV profile). With
`--countries`, a country's grid from OpenStreetMap takes the place of its
aggregated nodes, or joins the case:

- all nine neighbours (AT, BE, CH, CZ, DK, FR, LU, NL, PL): Germany with its
  neighbours in detail, 2,858 buses and 5,139 lines;
- with Spain, Portugal, Italy, Slovenia, Slovakia, Hungary, the Balkans,
  Ukraine, Moldova and the Baltic states too (ES, PT, IT, SI, SK, HU, HR, BA,
  RS, ME, XK, MK, AL, GR, BG, RO, UA, MD, EE, LV, LT): the synchronous grid of
  Continental Europe, less Turkey and North Africa;
- with the Nordic countries too (NO, SE, FI): the Nordic synchronous area as
  a second AC island, with eastern Denmark;
- with Great Britain and Ireland too (GB, IE): their synchronous areas as
  two more islands, Northern Ireland with Ireland; 6,834 buses, 11,850
  lines and 6,066 substations in all, every synchronous area of the ENTSO-E
  grid in OSM's data (not Cyprus, nor Iceland and Turkey, which are not
  members either).

## Build

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python fetch_egon.py          # ~300 MB into data/, a few minutes
./run_all.sh de_ehv --min-kv 220        # out/de_ehv.m, out/de_ehv_cgmes/*.xml, out/de_ehv_igm/

.venv/bin/python fetch_countries.py     # OSM grid, power plants, places
./run_all.sh de_nb --min-kv 220 --countries AT,CH,FR,NL,BE,LU,DK,PL,CZ
./run_all.sh de_eu --min-kv 220 --countries AT,CH,FR,NL,BE,LU,DK,PL,CZ,ES,PT,IT,SI,SK,HU,HR,BA,RS,ME,XK,MK,AL,GR,BG,RO,UA,MD,EE,LV,LT,NO,SE,FI,GB,IE
```

`run_all.sh` needs `cimox` from [cimoxide](https://github.com/m-mirz/cimoxide)
(`../cimoxide/target/release/cimox`, or set `CIMOX`).

| Step | Script | What it does |
|---|---|---|
| fetch | `fetch_egon.py` | eGon2035 eTraGo tables from the Open Energy Platform: buses, lines, transformers, generators, gas links, loads, and the load and renewable time series of the AC network |
| build | `build_case.py` | picks an hour (`--hour`, default the median load), dispatches, folds levels below `--min-kv`, solves with pandapower, writes MATPOWER |
| day | `make_day.py` | the above for each hour of a day, written as one set of IGMs with one hour as CGMES and the day's state as Parquet (see below) |
| countries | `countries.py` | a country's buses, lines and transformers from PyPSA-Eur's OSM network; plants from powerplantmatching; load and rooftop solar by population (GeoNames); joined to Germany, and to each other, by the OSM border lines |
| convert | `cimox convert` | MATPOWER to CGMES EQ, SSH, TP, SV; the SV with the flows at injections and at each line's and transformer's ends, as solved |
| locate | `add_gl.py` | GL profile: each substation at its bus's coordinates |
| dynamics | `add_dy.py` | DY profile: typical machine, exciter, governor and stabilizer models (see below) |
| split | `split_igms.py` | one IGM per country, one boundary file per border, the common data (see below) |

## IGMs and boundary

Like the grid models ENTSO-E's TSOs exchange (and ENTSO-E's ReliCapGrid test
configuration), a case comes as one individual grid model (IGM) per country,
with a boundary set where they meet. `out/<name>_igm/`, which the release zip holds:

- `<CC>/`: a country's EQ, SSH, TP, SV, GL and DY, made by `urn:eurigrid:<CC>`;
- `boundary/`: one EQ boundary file per border, its boundary points
  (`eu:BoundaryPoint`) and their nodes;
- `common/`: base voltages, regions and limit types, which every IGM uses.

Every line between two countries is cut at an X-node in its middle, the
boundary point, each half with half its impedance and charging; the case is
solved so (`build_case.py`). Each IGM ends on its boundary points: there an
`EquivalentInjection` draws what flows on into the neighbour, so the IGM
solves on its own to the state of the whole, and a `ControlArea` with a
`TieFlow` per boundary point gives its net exchange. Each part of an IGM its
own lines hold together has an angle reference: the synchronous area's
slack where the IGM holds it, else its largest generator holding voltage, or,
in a part without one (Luxembourg, a node between two borders), the boundary
point behind its half-line of the least impedance, the same at every hour, its
injection holding the voltage. Merged, the two
injections on each boundary point cancel and the IGMs are the whole case
again; the boundary points' TopologicalNodes are in both neighbours' TP, as in
ReliCapGrid. The full case: 36 IGMs, 241 boundary points on 64 borders.

`out/<name>_cgmes/` keeps the case in one file per profile, X-nodes included.

## A day

`make_day.py` builds a case for each hour of a day, checks that the hours
share their EQ, TP, GL, boundary and common files, and writes one set of IGMs
with one hour's SSH and SV (`--keep`, default 12:00) as CGMES, and the state
of every hour in `<name>_day.parquet`. It builds `--jobs` hours at once
(default 4, some 1.6 GB each at their peak): Europe's day takes some 12
minutes so, against 35 one hour after the other.

```sh
.venv/bin/python make_day.py de_eu_day 2035-04-20 -- --min-kv 220 --countries AT,CH,...   # as de_eu
./release_case.sh de_eu_day europe-day    # out/eurigrid-europe-day-cgmes.zip
```

The Parquet file has a row per hour, object and attribute (`time`, `igm`,
`profile`, `class`, `mrid`, `attribute`, `value`), for the attributes that
change over the day: loads' and machines' `p` and `q`, the equivalent
injections, the areas' net interchange, `SvVoltage` and `SvPowerFlow`; the
mRIDs are those of the CGMES files. It is written uncompressed, as the release zip
compresses it better so, and a reader needs no codec. For Europe it is 13 MB for 24 hours,
where 24 SSH and SV per IGM would be 1.4 GB of XML.

The hours are eGon2035's for that date (its year counted from 1 January,
read as UTC); 20 April has the highest solar peak of April and May with
little wind, so flows turn round as solar comes and goes. Only loads and
dispatch change over the day, so all hours share their equipment: the
script builds them under one name (the converters' ids follow it).

## A real hour (`--snapshot`)

By default each country covers its own load, so hardly anything flows between
countries but loops and transit. `--snapshot` takes a past hour (UTC) as it was measured:

```sh
./run_all.sh de_eu_real --min-kv 220 --snapshot 2025-11-19T17:00Z --countries AT,CH,...   # all of de_eu's
```

`fetch_snapshot.py` downloads the day on first use into `data/snapshot/`: load,
generation by type and physical border flows from Energy-Charts, Great
Britain's generation and interconnectors from Elexon, the Nordic bidding zones
from eSett; none needs a key. `snapshot.py` then

- sets each country's load, and its generation to load plus net export, in the
  measured mix of types, each type pro rata to capacity (in Sweden and Norway by bidding zone);
- puts the HVDC links in, as a fixed load at one end and a negative one at the other; in the CGMES the
  whole load of such a bus is an `EquivalentInjection`, as CGMES has no negative loads (`dc_injections.py`), and a `ControlArea`'s net interchange is that over AC lines only;
- takes each country's losses, as solved, off its loads, so the slack covers next to nothing;
- takes Germany's thermal and reservoir plants from powerplantmatching, as eGon2035 has no coal left.

Countries' net positions are so an input, but the split over the AC borders is not:
`out/<name>_borders.csv` sets it against the measurement. Over 62 AC borders:

| Hour (UTC) | Mean flow measured | Mean absolute difference | Correlation | Default case's flows, same hour |
|---|---|---|---|---|
| 2025-11-19 17:00 | 811 MW | 227 MW | 0.96 | 0.10 |
| 2025-11-19 03:00 | 776 MW | 174 MW | 0.97 | 0.10 |
| 2025-06-18 11:00 | 633 MW | 152 MW | 0.97 | 0.06 |
| 2025-06-18 19:00 | 611 MW | 214 MW | 0.94 | 0.05 |

Borders with few alternatives (Spain-Portugal) match by construction. The largest
differences are on Germany-France, up to 1.1 GW, and Switzerland-Italy, up to 1.2 GW.

- Phase-shifting transformers are not modelled.
- Ukraine's and Albania's load is not published there: it follows Poland's and Austria's, and
  their generation is pro rata to capacity. Only their exchanges are measured.
- Where a border has both AC lines and HVDC, the split is by approximate capacity (`DC_SHARE`).
  Denmark's two areas are the least certain for it.
- Flows inside a country, but for Sweden and Norway, rest on a type running alike everywhere:
  wind in northern Germany at the same share of capacity as in the south.
- HVDC within one synchronous area of a country is left out (Scotland-Wales, Sweden's south-west link).
- Loads draw no reactive power. A few lines are overloaded (3 to 29 in these hours) and voltages run
  from 0.91 to 1.16 p.u.

A whole measured day, in the form described above:

```sh
.venv/bin/python make_day.py de_eu_real_day 2025-11-19 --real -- --min-kv 220 --countries AT,CH,...
```

## Simplifications

- The grid is eGon2035's: today's grid with the planned lines of the network
  development plan; German wind and PV are scaled to about today's capacity
  (`DE_CAPACITY_TODAY`, approximate).
- Renewables run at their availability for the hour; all other generation
  covers the rest pro rata to capacity, with 0.4 % on top for the losses, so
  the slack takes little. Each foreign country is balanced on its own (a
  country in two synchronous areas, Denmark, in each); Luxembourg, without
  generation, is supplied from Germany, and so is what a country's
  generation cannot cover (Denmark's aggregated node, by 48 MW; Estonia, by
  about 300 MW, as powerplantmatching lacks its oil-shale plants): in the
  Nordic area Norway does that (for eastern Denmark), in Ireland's Ireland
  (for Northern Ireland). HVDC links are left
  out; each synchronous area has a slack of its own, in the Continental one
  the German 380 kV bus with the most controllable generation, in the
  others the bus with the most.
- Loads at cos φ 0.97. Buses with at least 100 MW of controllable generation
  hold 1.03 p.u.; reactive limits ±50 % of that capacity.
- A bus has one machine per technology (nuclear, lignite, coal, gas, oil,
  biomass, other, reservoir, run of river, wind on- and offshore, solar), each
  with its own `GeneratingUnit`: nuclear, hydro, wind, solar, or thermal, with
  the fuel as its description. The case is solved with one machine per bus,
  divided afterwards (`split_machines`): the controllable ones share the bus's
  reactive power and limits by capacity, wind, solar and run of river feed in
  at no reactive power. Each is the sum of its plants at the bus, not a
  single block. Wind and solar are `SynchronousMachine`s like the others, told
  apart by their unit; offshore wind is marked onshore
  (`WindGeneratingUnit.windGenUnitType`), as cimox knows only "wind".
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

## Countries in detail (`--countries`)

- Grid: PyPSA-Eur's prebuilt OSM network (Xiong et al. 2025, version 0.7);
  400 and 420 kV taken as 380 kV, 225 and 236 kV as 220 kV, 254 kV as
  275 kV, other levels (275, 300, 330, 750 kV) as they are; each line's circuits as lines of their
  own; transformers at u_k = 12 % on their rating.
- OSM splits a substation where its lines carry different voltage tags
  (Norway's 420 kV meeting Sweden's 400 kV; 380/400 kV in Italy): buses of
  one level after this mapping within 100 m of each other, or joined by a
  transformer between the two tags, are one bus.
- Line charging: lines of 500 kV and more have 80 % of it compensated, by
  the shunt reactors such lines carry, other lines from 100 km long half.
  Swedish and Finnish 380/400 kV lines from 100 km long have half their
  reactance compensated, by series capacitors.
- Borders: lines between the countries modelled in detail are kept; a line
  to Germany is joined to the nearest eGon bus of its voltage; lines to
  other countries are left out, so each country balances on its own, and
  the few 220 kV parts held only by those fall away.
- Synchronous areas: the Continental one, the Nordic one when Norway,
  Sweden or Finland is modelled, Great Britain's and Ireland's when the
  United Kingdom or Ireland is, each the largest island of its buses. The
  United Kingdom lies in two (Great Britain; Northern Ireland, with
  Ireland), like Denmark.
  Parts in neither are left out, with their share of the load: Sardinia and
  the Balearic Islands (about 3 % of Italy and Spain), and eastern Denmark
  (about half of Denmark) without the Nordic countries. Sicily, on AC
  cables, stays.
- Load: eGon's for the hour, scaled to today's yearly mean, spread by
  population: each place over its three nearest buses, one more per 250,000
  people up to ten, by inverse distance. eGon has no node for most of these
  countries: for those the hour's load (against its yearly mean) and the
  availability of wind, solar and run-of-river are another country's:
  France's for Spain, Portugal and Italy, Poland's for Ukraine, Moldova and
  the Baltic states, Denmark's for the Nordic countries, the Netherlands'
  for the United Kingdom and Ireland, Austria's for the others (`"like"` in `COUNTRIES`).
- Ukraine is as OSM and powerplantmatching hold it: its grid and plants as
  built, Crimea and the occupied areas included, not as the war has left
  them; its load (17 GW) is from before the war.
- Greece's grid is 400/150 kV, and only its 400 kV level is in here.
- Generation: power plants in operation from powerplantmatching, at their
  nearest bus, or the nearest bus of 330 kV or more from 400 MW; rooftop
  solar spread like the load. Reactive limits as in Germany, ±50 % of a
  bus's controllable capacity (the wide range of eGon's aggregated nodes is
  theirs alone).
- Load and generation go only to buses on two circuits or more: the end of a
  single line is in reality meshed by the 110/150 kV grid left out here.
- The yearly means and rooftop solar per country are approximate
  (`COUNTRIES` in `countries.py`).
- With all nine neighbours, 3 lines run above their rating; with all
  thirty-three countries, 7, from 105 to 162 %: the 220 kV cables from
  Belgium's offshore wind (OSM's default rating), lines in Stockholm and
  Oslo, where OSM likely misses circuits (underground cables), and two in
  Germany near the Dutch and Polish borders. Voltages run from 0.88 p.u.
  (Stockholm; around Palermo 0.88 too) to 1.12 p.u. (lightly loaded lines in
  the far north of Norway and Finland).
- gridoxide solves the same case to within 0.03 p.u. in the Continental area,
  0.04 p.u. in the Nordic one, 0.003 and 0.013 p.u. in Great Britain and
  Ireland; the two differ where many generators sit
  at their reactive limits (Sweden, Estonia).
- Each IGM alone, gridoxide solves to within 0.01 p.u. of the whole case,
  but Sweden's and eastern Denmark's, which pandapower solves.

## Dynamics

`add_dy.py` gives the rotating machines (all but wind and solar) the standard
models of ENTSO-E's
[Dynamic Study Model](https://eepublicdownloads.entsoe.eu/clean-documents/Publications/SOC/Continental_Europe/InitialDynamicModel_Handbook_gen.pdf),
with the parameters of its
[controller test report](https://eepublicdownloads.entsoe.eu/clean-documents/pre2015/publications/entsoe/RG_SOC_CE/131127_Controller_Test_Report.pdf):

- a round rotor machine, hydro too, and a SEXS exciter for each; rated at its
  capacity over a power factor of 0.95;
- a TGOV1 governor (droop 5 %, in Continental Europe 23 %, see below) and a
  PSS2A stabilizer for those of at least 250 MW at their bus that hold its
  voltage, but for the slack's;
- inertia by kind of plant, from the IEEE Reliability Test System 1996: hydro
  3.30 s, nuclear 4.25 s, others 2.55 s on the rating.

These are typical values, the same for every plant of a kind. All of a bus's
capacity is taken as running, and with the report's droop of 5 % the Europe case
responds some five times as strongly as the real grid. Continental Europe's
droop is therefore tuned, as ENTSO-E did with its model, to an outage of some 1
GW in Spain in October 2011 (Semerow et al., "Dynamic Study Model for the
Interconnected Power System of Continental Europe in Different Simulation
Tools", 2015):

| Frequency after losing 985 MW in Spain | droop 5 % | droop 23 % | measured |
|---|---|---|---|
| first dip, Spain | -59 mHz | -66 mHz | about -73 mHz |
| lowest, Germany | -24 mHz | -52 mHz | about -45 to -55 mHz |
| lasting | -6 mHz | -27 mHz | -26 mHz |

The dips measured are read off the paper's chart, for western and central Europe.
The simulation is gridoxide's, which leaves the stabilizers out.

The Nordic, British and Irish grids are not checked against a measurement, and
machines there can fall out of step after a large outage: in the Nordic grid the
slack's, a Finnish nuclear plant loaded above its rating. The case is for
frequency and inter-area oscillations in a grid of this shape, not for transient
or voltage stability.

## Releases

The [release workflow](.github/workflows/release.yml) builds the Europe case, and
the same grid over a day, and publishes each as a release of its own: run it
from the Actions tab, or

```sh
gh workflow run release.yml                    # both, the day 2035-04-20
gh workflow run release.yml -f day=2035-01-15  # another day; -f day= for none
gh workflow run release.yml -f draft=true      # to look at before publishing
```

The eGon2035 tables take about 40 minutes to download from the Open Energy Platform,
so the builds on GitHub take them from the `egon2035-data` release instead, which
`./release_egon.sh publish` makes from `data/` (then put the SHA-256 it prints into
`.github/actions/setup/action.yml`). The neighbours' data is downloaded and kept
between runs, under a key made of `fetch_countries.py` and `countries.py`; raise the
number in the same file for a fresh download.

Every pull request, and `main`, is [checked](.github/workflows/check.yml) by
building, validating (`validate_case.sh`) and packing three hours of the German
case the same way.

## Data and licences

The code is under the Apache License 2.0. The grid data comes from the
[open_eGo](https://openenergyplatform.org) project's eGon-data pipeline, built
from OpenStreetMap: cases built from it are derived databases under the
[ODbL](https://opendatacommons.org/licenses/odbl/) (© OpenStreetMap
contributors), which is why `data/` and `out/` are not in this repository.
The measurements for `--snapshot` come from Energy-Charts (CC BY 4.0 unless stated otherwise), Elexon
(BMRS Data Licence Terms, with attribution) and eSett.
The neighbours' grids also use PyPSA-Eur's OSM network (ODbL), powerplantmatching
and GeoNames (CC BY 4.0).
