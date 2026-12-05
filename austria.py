"""Austria's 220/380 kV grid from OpenStreetMap, in place of eGon's aggregated
Austrian nodes.

Sources (see fetch_austria.py):
- grid: PyPSA-Eur's prebuilt OSM network (Xiong et al. 2025), Zenodo 18619025
- power plants: powerplantmatching (PyPSA), those in operation
- population: GeoNames populated places, to spread load and rooftop solar

Simplifications:
- 400 kV is taken as 380 kV; each OSM line row's circuits become lines of
  their own (n circuits: n times the impedance, a 1/n of charging and rating)
- transformers get u_k = 12 % on their rating, as OSM gives no impedance
- Austria's load for the hour is eGon's for its aggregated Austrian node,
  scaled to today's yearly mean; the availability of its wind, solar and
  run-of-river is eGon's too
- lines to Austria's other neighbours (CH, CZ, HU, IT, SI) are left out: only
  the German border is modelled; a line's German end is the nearest eGon bus
  of its voltage
"""
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).parent / "data"
ID_BASE = 900_000  # Austrian bus ids, clear of eGon's
UK = 0.12
JOIN_KM = 25.0  # a border line's German end must be this close to an eGon bus
YEAR = 2025
# powerplantmatching technology or fuel -> eGon carrier
CARRIER = {
    "Run-Of-River": "run_of_river",
    "Reservoir": "reservoir",
    "Pumped Storage": "reservoir",
    "Onshore": "wind_onshore",
    "PV": "solar",
}
FUEL = {
    "Natural Gas": "central_gas_CHP",
    "Solid Biomass": "biomass",
    "Waste": "others",
    "Oil": "oil",
    "Hard Coal": "coal",
    "Lignite": "lignite",
}
# Austria's mean load, MW: about 64 TWh a year (approximate)
AT_MEAN_LOAD_MW = 7_300
# Rooftop solar, spread like the population (powerplantmatching has parks
# only), MW; about the installed total at the end of 2024 (approximate)
ROOFTOP_SOLAR_MW = 7_000


def read(name):
    return pd.read_csv(DATA / "osm-eur" / f"{name}.csv", quotechar="'")


def km(x0, y0, x1, y1):
    k = np.cos(np.radians(47.5))
    return np.hypot((x0 - x1) * k, y0 - y1) * 111.2


def nearest(xy, x, y):
    """Index into xy (DataFrame with x, y) of the row nearest each (x, y)."""
    d = km(xy.x.values[None, :], xy.y.values[None, :], np.asarray(x)[:, None], np.asarray(y)[:, None])
    return d.argmin(axis=1), d.min(axis=1)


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


def add_austria(bus, line, trafo, load, gen):
    """Replace eGon's Austrian nodes with Austria's OSM grid; return the
    tables in eGon's form."""
    egon_at = bus.index[bus.country == "AT"]
    # eGon's load for Austria in 2035, scaled to today's: its yearly mean to AT_MEAN_LOAD_MW
    at_ids = load.loc[load.bus.isin(egon_at), "load_id"]
    ts = np.load(DATA / "load_timeseries.npz")
    egon_mean = ts["values"][np.isin(ts["ids"], at_ids)].sum(axis=0).mean()
    at_load = load.loc[load.bus.isin(egon_at), "p"].sum() * AT_MEAN_LOAD_MW / egon_mean
    g_at = gen[gen.bus.isin(egon_at)]
    factor = (g_at.groupby("carrier").avail.sum() / g_at.groupby("carrier").p_nom.sum()).to_dict()
    bus = bus.drop(egon_at)
    line = line[~line.bus0.isin(egon_at) & ~line.bus1.isin(egon_at)]
    trafo = trafo[~trafo.bus0.isin(egon_at) & ~trafo.bus1.isin(egon_at)]
    load = load[~load.bus.isin(egon_at)]
    gen = gen[~gen.bus.isin(egon_at)]

    ob = read("buses")
    ob = ob[(ob.dc == "f") & (ob.under_construction == "f")]
    ob["voltage"] = ob.voltage.replace({400: 380})
    country = ob.set_index("bus_id").country
    at = ob[ob.country == "AT"].reset_index(drop=True)
    at_id = pd.Series(ID_BASE + at.index.values, index=at.bus_id.values)
    new_bus = pd.DataFrame({
        "v_nom": at.voltage.values.astype(float), "carrier": "AC", "x": at.x.values,
        "y": at.y.values, "country": "AT",
    }, index=pd.Index(at_id.values, name="bus_id"))

    ol = read("lines")
    ol = ol[ol.under_construction == "f"]
    ol["voltage"] = ol.voltage.replace({400: 380})
    c0, c1 = ol.bus0.map(country), ol.bus1.map(country)
    inner = ol[(c0 == "AT") & (c1 == "AT")]
    border = ol[((c0 == "AT") & (c1 == "DE")) | ((c0 == "DE") & (c1 == "AT"))].copy()
    other = ol[((c0 == "AT") | (c1 == "AT")) & ~ol.index.isin(inner.index) & ~ol.index.isin(border.index)]

    # a border line's German end: the nearest eGon bus of its voltage
    de_end = np.where(border.bus0.map(country) == "DE", border.bus0, border.bus1)
    obi = ob.set_index("bus_id")
    rows = []
    for (_, l), end in zip(border.iterrows(), de_end):
        cand = bus[(bus.country == "DE") & (bus.v_nom == l.voltage)]
        i, d = nearest(cand, [obi.x[end]], [obi.y[end]])
        if d[0] > JOIN_KM:
            print(f"  border line {l.line_id}: no eGon bus within {JOIN_KM} km, left out")
            continue
        rows.append((l, end, cand.index[i[0]], d[0]))
    for l, end, egon, d in rows:
        if l.bus0 == end:
            border.loc[l.name, "bus0"] = egon
        else:
            border.loc[l.name, "bus1"] = egon
    border = border.loc[[l.name for l, *_ in rows]]

    def to_egon(df):
        df = split_circuits(df)
        ids = at_id.to_dict()
        b0 = df.bus0.map(lambda b: ids.get(b, b))
        b1 = df.bus1.map(lambda b: ids.get(b, b))
        return pd.DataFrame({
            "line_id": ID_BASE + np.arange(len(df)), "bus0": b0.astype(int).values,
            "bus1": b1.astype(int).values, "r": df.r.values, "x": df.x.values, "b": df.b.values,
            "s_nom": df.s_nom.values, "length": df.length.values / 1000, "v_nom": df.voltage.values.astype(float),
            "carrier": "AC",
        })

    new_line = to_egon(pd.concat([inner, border]))
    ot = read("transformers")
    ot = ot[ot.bus0.isin(at_id.index) & ot.bus1.isin(at_id.index)]
    ot = ot[ot.bus0.map(obi.voltage) != ot.bus1.map(obi.voltage)]
    new_trafo = pd.DataFrame({
        "trafo_id": ID_BASE + np.arange(len(ot)), "bus0": at_id[ot.bus0].values,
        "bus1": at_id[ot.bus1].values, "x": UK / ot.s_nom.values, "s_nom": ot.s_nom.values,
    })
    print(f"Austria from OSM: {len(new_bus)} buses, {len(new_line)} circuits "
          f"({len(border)} lines to Germany), {len(new_trafo)} transformers; "
          f"{len(other)} lines to other neighbours left out")

    # load and rooftop solar by population, to the nearest bus
    pl = pd.read_csv(DATA / "geonames" / "AT.txt", sep="\t", header=None, low_memory=False,
                     usecols=[4, 5, 6, 7, 14], names=["y", "x", "cls", "code", "pop"])
    pl = pl[(pl.cls == "P") & (pl.code.str.match(r"^(PPL|PPLA\d?|PPLC)$")) & (pl["pop"] > 0)]
    i, _ = nearest(new_bus, pl.x.values, pl.y.values)
    share = pd.Series(pl["pop"].values, index=new_bus.index[i]).groupby(level=0).sum()
    share /= share.sum()
    new_load = pd.DataFrame({"load_id": -np.arange(1, len(share) + 1), "bus": share.index,
                             "carrier": "AC", "p": share.values * at_load, "country": "AT"})

    pp_ = pd.read_csv(DATA / "ppm" / "powerplants.csv")
    pp_ = pp_[(pp_.Country == "Austria") & (pp_.DateOut.isna() | (pp_.DateOut > YEAR))
              & (pp_.DateIn.isna() | (pp_.DateIn <= YEAR))]
    pp_ = pp_.assign(carrier=pp_.Technology.map(CARRIER).fillna(pp_.Fueltype.map(FUEL)))
    pp_ = pp_[pp_.carrier.notna()]
    i, _ = nearest(new_bus, pp_.lon.values, pp_.lat.values)
    plants = pd.DataFrame({"generator_id": -np.arange(1, len(pp_) + 1), "bus": new_bus.index[i],
                           "carrier": pp_.carrier.values, "p_nom": pp_.Capacity.values})
    rooftop = pd.DataFrame({"generator_id": -(len(pp_) + 1 + np.arange(len(share))), "bus": share.index,
                            "carrier": "solar_rooftop", "p_nom": share.values * ROOFTOP_SOLAR_MW})
    new_gen = pd.concat([plants, rooftop], ignore_index=True)
    f = new_gen.carrier.map({"solar_rooftop": factor.get("solar", 0.0)}).fillna(new_gen.carrier.map(factor))
    renewable = new_gen.carrier.isin(["run_of_river", "wind_onshore", "solar", "solar_rooftop"])
    new_gen["avail"] = np.where(renewable, new_gen.p_nom * f.fillna(0.0), new_gen.p_nom)
    new_gen["country"] = "AT"
    print(f"  Austria: load {at_load:.0f} MW over {len(share)} buses; {len(plants)} plants, "
          f"{plants.p_nom.sum():.0f} MW, and {ROOFTOP_SOLAR_MW} MW rooftop solar")

    return (pd.concat([bus, new_bus]), pd.concat([line, new_line], ignore_index=True),
            pd.concat([trafo, new_trafo], ignore_index=True),
            pd.concat([load, new_load], ignore_index=True), pd.concat([gen, new_gen], ignore_index=True))
