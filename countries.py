"""Countries' 220/380 kV grids from OpenStreetMap, in place of eGon's
aggregated nodes for them.

Sources (see fetch_countries.py):
- grid: PyPSA-Eur's prebuilt OSM network (Xiong et al. 2025), Zenodo 18619025
- power plants: powerplantmatching (PyPSA), those in operation
- population: GeoNames populated places, to spread load and rooftop solar
  (each place over its three nearest buses, more for a large town)

Simplifications:
- 400 kV is taken as 380 kV, 225 kV as 220 kV; each OSM line row's circuits
  become lines of their own (n circuits: n times the impedance, a 1/n of
  charging and rating)
- transformers get u_k = 12 % on their rating, as OSM gives no impedance
- lines of 500 kV and more have 80 % of their charging compensated, by the
  shunt reactors such lines carry, and other lines from 100 km long half; Swedish and Finnish 380/400 kV lines from
  100 km long have half their reactance compensated, by series capacitors
- load and plants go only to buses on two circuits or more; a plant to
  its nearest such bus, or to the nearest such bus of 330 kV or more
  (380 kV, and 330 and 750 kV in Ukraine and Moldova) from BIG_PLANT_MW on
- a country's load for the hour is eGon's for its aggregated node, scaled to
  today's yearly mean (COUNTRIES); the availability of its wind, solar and
  run-of-river is eGon's too; for a country eGon has no node for, both come
  from the node of the country named in "like"
- lines between two countries modelled in detail are kept; a line to Germany
  ends at the nearest eGon bus of its voltage; lines to any other country
  are left out, and so is any part not synchronous with the continent
  (eastern Denmark), with its share of the load
"""
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.spatial import cKDTree
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

DATA = Path(__file__).parent / "data"
ID_BASE = 900_000  # bus, line and transformer ids, clear of eGon's
UK = 0.12
# lines of 500 kV and more (Ukraine's 750 kV) carry shunt reactors: their
# charging, compensated to this share, is left out
REACTOR_KV, REACTOR_SHARE = 500, 0.8
# and so do long lines: from REACTOR_KM long, this share of charging
REACTOR_KM, REACTOR_LONG_SHARE = 100, 0.5
# the long north-south 380/400 kV lines of Sweden and Finland are series
# compensated: those from SERIES_KM long have their reactance cut by this share
SERIES_COMP, SERIES_KM, SERIES_SHARE = ["SE", "FI"], 100, 0.5
JOIN_KM = 25.0  # a border line's German end must be this close to an eGon bus
YEAR = 2025
BIG_PLANT_MW = 400  # plants this large go to the nearest bus of 330 kV or more
# Per country: name in powerplantmatching, yearly mean load (MW) and rooftop
# solar (MW) today; both approximate
COUNTRIES = {
    "AT": {"name": "Austria", "mean_load": 7_300, "rooftop_solar": 7_000},
    "CH": {"name": "Switzerland", "mean_load": 6_700, "rooftop_solar": 6_000},
    "FR": {"name": "France", "mean_load": 51_000, "rooftop_solar": 10_000},
    "NL": {"name": "Netherlands", "mean_load": 13_000, "rooftop_solar": 15_000},
    "BE": {"name": "Belgium", "mean_load": 9_500, "rooftop_solar": 8_000},
    "LU": {"name": "Luxembourg", "mean_load": 700, "rooftop_solar": 400},
    # the whole of Denmark; the west is synchronous with the continent, the
    # east with the Nordic countries: the east falls away with its share of
    # the load (by population) unless they are modelled too
    "DK": {"name": "Denmark", "mean_load": 4_000, "rooftop_solar": 2_000},
    "PL": {"name": "Poland", "mean_load": 19_000, "rooftop_solar": 12_000},
    "CZ": {"name": "Czechia", "mean_load": 7_000, "rooftop_solar": 3_000},
    # eGon has no node for these: the hour's load (against its yearly mean)
    # and renewable availability are taken from the country in "like"
    "ES": {"name": "Spain", "mean_load": 28_000, "rooftop_solar": 8_000, "like": "FR"},
    "PT": {"name": "Portugal", "mean_load": 5_800, "rooftop_solar": 2_000, "like": "FR"},
    "IT": {"name": "Italy", "mean_load": 35_000, "rooftop_solar": 15_000, "like": "FR"},
    "SI": {"name": "Slovenia", "mean_load": 1_600, "rooftop_solar": 800, "like": "AT"},
    "SK": {"name": "Slovakia", "mean_load": 3_200, "rooftop_solar": 500, "like": "AT"},
    "HU": {"name": "Hungary", "mean_load": 5_000, "rooftop_solar": 3_000, "like": "AT"},
    "HR": {"name": "Croatia", "mean_load": 2_100, "rooftop_solar": 500, "like": "AT"},
    "BA": {"name": "Bosnia and Herzegovina", "mean_load": 1_400, "rooftop_solar": 100, "like": "AT"},
    "RS": {"name": "Serbia", "mean_load": 3_900, "rooftop_solar": 200, "like": "AT"},
    "ME": {"name": "Montenegro", "mean_load": 400, "rooftop_solar": 50, "like": "AT"},
    "XK": {"name": "Kosovo", "mean_load": 750, "rooftop_solar": 50, "like": "AT"},
    "MK": {"name": "North Macedonia", "mean_load": 800, "rooftop_solar": 200, "like": "AT"},
    "AL": {"name": "Albania", "mean_load": 900, "rooftop_solar": 100, "like": "AT"},
    "GR": {"name": "Greece", "mean_load": 5_900, "rooftop_solar": 3_000, "like": "AT"},
    "BG": {"name": "Bulgaria", "mean_load": 4_200, "rooftop_solar": 1_500, "like": "AT"},
    "RO": {"name": "Romania", "mean_load": 6_300, "rooftop_solar": 2_000, "like": "AT"},
    # Ukraine as OSM and powerplantmatching hold it: its grid and plants as
    # built, not as the war has left them; its load as before the war
    "UA": {"name": "Ukraine", "mean_load": 17_000, "rooftop_solar": 1_500, "like": "PL"},
    "MD": {"name": "Moldova", "mean_load": 800, "rooftop_solar": 50, "like": "PL"},
    "EE": {"name": "Estonia", "mean_load": 1_000, "rooftop_solar": 400, "like": "PL"},
    "LV": {"name": "Latvia", "mean_load": 850, "rooftop_solar": 300, "like": "PL"},
    "LT": {"name": "Lithuania", "mean_load": 1_450, "rooftop_solar": 1_000, "like": "PL"},
    "NO": {"name": "Norway", "mean_load": 15_500, "rooftop_solar": 500, "like": "DK"},
    "SE": {"name": "Sweden", "mean_load": 15_000, "rooftop_solar": 3_000, "like": "DK"},
    "FI": {"name": "Finland", "mean_load": 9_500, "rooftop_solar": 1_000, "like": "DK"},
    # the United Kingdom: Great Britain, and Northern Ireland with Ireland
    "GB": {"name": "United Kingdom", "mean_load": 31_000, "rooftop_solar": 6_000, "like": "NL"},
    "IE": {"name": "Ireland", "mean_load": 3_500, "rooftop_solar": 800, "like": "NL"},
}
VOLTAGE = {400: 380, 420: 380, 225: 220, 236: 220, 254: 275}
# OSM buses of one level after VOLTAGE this close, or joined by a transformer,
# are one bus: OSM splits a substation by its lines' voltage tags (400/420 kV
# where Norway meets Sweden, 380/400 kV in Italy)
SAME_BUS_KM = 0.1
# synchronous areas besides the continent's, linked to it by DC only: each is
# kept, as an AC island of its own, if a country of it is modelled
AREAS = {"Nordic": ["NO", "SE", "FI"], "Great Britain": ["GB"], "Ireland": ["IE"]}
# powerplantmatching technology or fuel -> eGon carrier
CARRIER = {
    "Run-Of-River": "run_of_river",
    "Reservoir": "reservoir",
    "Pumped Storage": "reservoir",
    "Onshore": "wind_onshore",
    "Offshore": "wind_offshore",
    "PV": "solar",
}
FUEL = {
    "Natural Gas": "central_gas_CHP",
    "Nuclear": "nuclear",
    "Solid Biomass": "biomass",
    "Biogas": "biomass",
    "Waste": "others",
    "Oil": "oil",
    "Hard Coal": "coal",
    "Lignite": "lignite",
}
RENEWABLE = ["run_of_river", "wind_onshore", "wind_offshore", "solar", "solar_rooftop"]


def read(name):
    return pd.read_csv(DATA / "osm-eur" / f"{name}.csv", quotechar="'")


@lru_cache(maxsize=1)
def plant_list():
    return pd.read_csv(DATA / "ppm" / "powerplants.csv", low_memory=False)


def plants_of(name):
    """powerplantmatching's plants of a country in operation in YEAR, with eGon's carrier."""
    p = plant_list()
    p = p[(p.Country == name) & (p.DateOut.isna() | (p.DateOut > YEAR)) & (p.DateIn.isna() | (p.DateIn <= YEAR))]
    p = p.assign(carrier=p.Technology.map(CARRIER).fillna(p.Fueltype.map(FUEL)))
    return p[p.carrier.notna() & (p.Capacity > 0)]


def km(x0, y0, x1, y1):
    k = np.cos(np.radians(47.5))
    return np.hypot((x0 - x1) * k, y0 - y1) * 111.2


def plane(x, y):
    """Longitude, latitude to km on a plane, near enough over a country."""
    return np.column_stack([np.asarray(x) * np.cos(np.radians(47.5)), np.asarray(y)]) * 111.2


def nearest(xy, x, y, k=1):
    """Positions in xy (with x, y) of the `k` rows nearest each (x, y), and how far."""
    d, i = cKDTree(plane(xy.x.values, xy.y.values)).query(plane(x, y), k=min(k, len(xy)))
    return i, d


def split_circuits(lines):
    """One row per circuit."""
    n = lines.circuits.clip(lower=1).astype(int)
    rows = lines.loc[lines.index.repeat(n)].copy()
    k = n.loc[rows.index].values
    rows["r"] *= k
    rows["x"] *= k
    rows["b"] /= k
    rows["s_nom"] /= k
    return rows.reset_index(drop=True)


def population(code, buses, k=3, per=250_000, k_max=10):
    """Each bus's share of the country's population: each place split over its
    `k` nearest buses, one more per `per` people up to `k_max`, by inverse
    distance, as a distribution grid shares a city's load out among the
    substations around it."""
    pl = pd.read_csv(DATA / "geonames" / f"{code}.txt", sep="\t", header=None, low_memory=False,
                     usecols=[4, 5, 6, 7, 14], names=["y", "x", "cls", "code", "pop"])
    pl = pl[(pl.cls == "P") & (pl.code.str.match(r"^(PPL|PPLA\d?|PPLC)$")) & (pl["pop"] > 0)]
    idx, d = nearest(buses, pl.x.values, pl.y.values, k_max)
    idx, d = idx.reshape(len(pl), -1), d.reshape(len(pl), -1)
    ki = np.minimum(k + pl["pop"].values // per, idx.shape[1])
    w = np.where(np.arange(idx.shape[1])[None, :] < ki[:, None], 1 / (d + 1.0), 0.0)
    w = w / w.sum(axis=1, keepdims=True) * pl["pop"].values[:, None]
    share = pd.Series(w.ravel(), index=buses.index[idx.ravel()]).groupby(level=0).sum()
    return share / share.sum()


def same_buses(ob, ot):
    """bus_id -> the bus_id it is one bus with (the lowest of its group)."""
    ids = pd.Index(ob.bus_id)
    pairs = []
    for v, g in ob.groupby("voltage"):
        tree = cKDTree(plane(g.x.values, g.y.values))
        pq = tree.query_pairs(SAME_BUS_KM, output_type="ndarray")
        pairs.append(np.c_[g.bus_id.values[pq[:, 0]], g.bus_id.values[pq[:, 1]]] if len(pq) else np.empty((0, 2)))
    v = ob.set_index("bus_id").voltage
    t = ot[ot.bus0.isin(ids) & ot.bus1.isin(ids)]
    t = t[t.bus0.map(v).values == t.bus1.map(v).values]
    pairs.append(t[["bus0", "bus1"]].values)
    e = np.vstack(pairs)
    i, j = ids.get_indexer(e[:, 0]), ids.get_indexer(e[:, 1])
    _, lab = connected_components(coo_matrix((np.ones(len(i)), (i, j)), shape=(len(ids),) * 2), directed=False)
    first = pd.Series(ids, index=lab).groupby(level=0).min()
    return pd.Series(first[lab].values, index=ids)


def synchronous(bus, lines, codes):
    """The synchronous area of each bus kept: the largest group joined by
    `lines` (bus0, bus1 frames) is the continent's; of each area in AREAS
    with a country in `codes`, the group holding most of its buses."""
    ids = pd.Index(bus.index)
    e = pd.concat([l[["bus0", "bus1"]] for l in lines])
    e = e[e.bus0.isin(ids) & e.bus1.isin(ids)]
    i, j = ids.get_indexer(e.bus0), ids.get_indexer(e.bus1)
    _, label = connected_components(coo_matrix((np.ones(len(i)), (i, j)), shape=(len(ids),) * 2), directed=False)
    area = pd.Series(np.where(label == np.bincount(label).argmax(), "Continental", None), index=ids)
    for name, members in AREAS.items():
        mine = bus.country.isin(members).values
        if set(members) & set(codes) and mine.any():
            area[label == np.bincount(label[mine]).argmax()] = name
    return area.dropna()


def add_countries(codes, bus, line, trafo, load, gen):
    """Replace eGon's nodes for `codes` with their OSM grids; return the tables
    in eGon's form."""
    codes = list(codes)
    ob = read("buses")
    ob = ob[(ob.dc == "f") & (ob.under_construction == "f")]
    ob["voltage"] = ob.voltage.replace(VOLTAGE)
    obi = ob.set_index("bus_id")
    country = obi.country
    ot = read("transformers")
    ours = ob[ob.country.isin(codes)]
    alias = same_buses(ours, ot)
    mine = ours[ours.bus_id == ours.bus_id.map(alias)].reset_index(drop=True)
    new_of = dict(zip(mine.bus_id, ID_BASE + mine.index.values))
    osm_id = {b: new_of[a] for b, a in alias.items()}
    joined = len(ours) - len(mine)
    new_bus = pd.DataFrame({
        "v_nom": mine.voltage.values.astype(float), "carrier": "AC", "x": mine.x.values,
        "y": mine.y.values, "country": mine.country.values,
    }, index=pd.Index(list(new_of.values()), name="bus_id"))

    ol = read("lines")
    ol = ol[ol.under_construction == "f"]
    ol["voltage"] = ol.voltage.replace(VOLTAGE)
    c0, c1 = ol.bus0.map(country), ol.bus1.map(country)
    inner = ol[c0.isin(codes) & c1.isin(codes)]
    border = ol[(c0.isin(codes) & (c1 == "DE")) | ((c0 == "DE") & c1.isin(codes))].copy()
    other = ol[(c0.isin(codes) | c1.isin(codes)) & ~ol.index.isin(inner.index) & ~ol.index.isin(border.index)]

    # eGon's own nodes for these countries go, with what hangs on them
    load0, gen0 = load, gen
    egon_nodes = bus.index[bus.country.isin(codes)]
    bus = bus.drop(egon_nodes)
    line = line[~line.bus0.isin(egon_nodes) & ~line.bus1.isin(egon_nodes)]
    trafo = trafo[~trafo.bus0.isin(egon_nodes) & ~trafo.bus1.isin(egon_nodes)]
    load = load[~load.bus.isin(egon_nodes)]
    gen = gen[~gen.bus.isin(egon_nodes)]

    # a border line's German end: the nearest eGon bus of its voltage
    kept = []
    for idx, l in border.iterrows():
        end = "bus0" if country[l.bus0] == "DE" else "bus1"
        cand = bus[(bus.country == "DE") & (bus.v_nom == l.voltage)]
        i, d = nearest(cand, [obi.x[l[end]]], [obi.y[l[end]]])
        if d[0] > JOIN_KM:
            print(f"  border line {l.line_id}: no eGon bus within {JOIN_KM} km, left out")
            continue
        border.loc[idx, end] = cand.index[i[0]]
        kept.append(idx)
    border = border.loc[kept]

    kept_lines = pd.concat([inner, border])
    lines = split_circuits(kept_lines)
    lines.loc[lines.voltage >= REACTOR_KV, "b"] *= 1 - REACTOR_SHARE
    lines.loc[(lines.voltage < REACTOR_KV) & (lines.length >= REACTOR_KM * 1000), "b"] *= 1 - REACTOR_LONG_SHARE
    series = (lines.bus0.map(country).isin(SERIES_COMP) & lines.bus1.map(country).isin(SERIES_COMP)
              & (lines.voltage >= 380) & (lines.length >= SERIES_KM * 1000))
    lines.loc[series, "x"] *= 1 - SERIES_SHARE
    new_line = pd.DataFrame({
        "line_id": ID_BASE + np.arange(len(lines)),
        "bus0": lines.bus0.map(lambda b: osm_id.get(b, b)).astype(int).values,
        "bus1": lines.bus1.map(lambda b: osm_id.get(b, b)).astype(int).values,
        "r": lines.r.values, "x": lines.x.values, "b": lines.b.values, "s_nom": lines.s_nom.values,
        "length": lines.length.values / 1000, "v_nom": lines.voltage.values.astype(float), "carrier": "AC",
    })
    new_line = new_line[new_line.bus0 != new_line.bus1]
    ot = ot[ot.bus0.isin(osm_id) & ot.bus1.isin(osm_id)]
    ot = ot[ot.bus0.map(osm_id) != ot.bus1.map(osm_id)]
    new_trafo = pd.DataFrame({
        "trafo_id": ID_BASE + np.arange(len(ot)), "bus0": ot.bus0.map(osm_id).values,
        "bus1": ot.bus1.map(osm_id).values, "x": UK / ot.s_nom.values, "s_nom": ot.s_nom.values,
    })
    # only what is synchronous with the continent, or with an area of AREAS
    # modelled, stays (not Sardinia; eastern Denmark only with the Nordics)
    area = synchronous(pd.concat([bus, new_bus]), [line, new_line, trafo, new_trafo], codes)
    on = set(area.index)
    new_bus["area"] = area.reindex(new_bus.index).values
    new_bus["osm"] = True
    off = new_bus.index[~new_bus.index.isin(on)]
    if len(off):
        print(f"  {len(off)} buses in no synchronous area modelled left out "
              f"({new_bus.loc[off].country.value_counts().to_dict()})")
    others = area[area != "Continental"]
    if len(others):
        print(f"  synchronous areas besides the continent's: {others.value_counts().to_dict()} buses")

    side = lambda b: country.get(b, "DE") if isinstance(b, str) else "DE"
    pair = kept_lines.apply(lambda r: "-".join(sorted([side(r.bus0), side(r.bus1)])), axis=1)
    pair = pair[pair.str[:2] != pair.str[3:]]
    print(f"from OSM for {', '.join(codes)}: {len(new_bus)} buses ({joined} joined to one in the same place), {len(new_line)} circuits, "
          f"{len(new_trafo)} transformers; lines across borders {pair.value_counts().to_dict()}; "
          f"{len(other)} lines to other countries left out")

    # load and plants go only to buses on two circuits or more, not to the
    # end of a single line, which in reality is meshed by the lower voltage
    # levels left out here
    ends = pd.concat([new_line.bus0, new_line.bus1, new_trafo.bus0, new_trafo.bus1])
    meshed = set(ends.value_counts().loc[lambda c: c >= 2].index)

    ts = np.load(DATA / "load_timeseries.npz")
    new_load, new_gen = [], []
    for code in codes:
        cfg = COUNTRIES[code]
        src = cfg.get("like", code)
        nodes = load0[load0.country == src]
        # eGon's load in 2035 for the hour, scaled so that its yearly mean is today's
        egon_mean = ts["values"][np.isin(ts["ids"], nodes.load_id)].sum(axis=0).mean()
        total = nodes.p.sum() * cfg["mean_load"] / egon_mean
        g = gen0[gen0.country == src]
        factor = (g.groupby("carrier").avail.sum() / g.groupby("carrier").p_nom.sum()).to_dict()
        here = new_bus[(new_bus.country == code) & new_bus.index.isin(meshed)]
        share = population(code, here)
        lost = share[~share.index.isin(on)].sum()
        share = share[share.index.isin(on)]
        new_load.append(pd.DataFrame({"bus": share.index, "carrier": "AC", "p": share.values * total, "country": code}))

        p = plants_of(cfg["name"])
        i, _ = nearest(here, p.lon.values, p.lat.values)
        at = here.index[i]
        ehv = here[here.v_nom >= 330]
        big = p.Capacity.values >= BIG_PLANT_MW
        if len(ehv) and big.any():
            j, _ = nearest(ehv, p.lon.values[big], p.lat.values[big])
            at = at.values.copy()
            at[big] = ehv.index[j]
        plants = pd.DataFrame({"bus": at, "carrier": p.carrier.values, "p_nom": p.Capacity.values})
        plants = plants[plants.bus.isin(on)]
        rooftop = pd.DataFrame({"bus": share.index, "carrier": "solar_rooftop", "p_nom": share.values * cfg["rooftop_solar"]})
        gc = pd.concat([plants, rooftop], ignore_index=True)
        f = gc.carrier.replace({"solar_rooftop": "solar"}).map(factor).fillna(0.0)
        gc["avail"] = np.where(gc.carrier.isin(RENEWABLE), gc.p_nom * f, gc.p_nom)
        gc["country"] = code
        new_gen.append(gc)
        print(f"  {code}: load {total * (1 - lost):.0f} MW over {len(share)} buses; {len(plants)} plants, "
              f"{plants.p_nom.sum():.0f} MW, and {cfg['rooftop_solar'] * (1 - lost):.0f} MW rooftop solar"
              + (f"; {lost:.0%} of the population in the part left out" if lost >= 0.005 else ""))

    new_load = pd.concat(new_load, ignore_index=True)
    new_load["load_id"] = -1 - np.arange(len(new_load))
    new_gen = pd.concat(new_gen, ignore_index=True)
    new_gen["generator_id"] = -1 - np.arange(len(new_gen))
    new_bus = new_bus.drop(off)
    new_line = new_line[~new_line.bus0.isin(off) & ~new_line.bus1.isin(off)]
    new_trafo = new_trafo[~new_trafo.bus0.isin(off) & ~new_trafo.bus1.isin(off)]
    return (pd.concat([bus, new_bus]), pd.concat([line, new_line], ignore_index=True),
            pd.concat([trafo, new_trafo], ignore_index=True),
            pd.concat([load, new_load], ignore_index=True), pd.concat([gen, new_gen], ignore_index=True))
