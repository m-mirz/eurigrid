"""Build a solvable AC power flow case of the German 110-380 kV grid.

Source: eGon2035 eTraGo grid (open_eGo, OSM-based via osmTGmod), from the
Open Energy Platform (see fetch_egon.py). Simplifications:

- one snapshot hour; loads from the eGon time series, cos phi fixed
- German wind and PV scaled to about today's capacity (eGon2035 has 2035's)
- renewables at their availability for that hour, curtailed uniformly when
  they exceed the load; all other generation (biomass, hydro, gas CHP/OCGT
  links, ...) dispatched pro rata to capacity to close the balance
- each neighbouring country is one aggregated node per voltage level,
  balanced on its own (no net exchange); HVDC links are left out; lines
  between foreign nodes lose their charging
- --min-kv 220 folds the 110 kV level into the 220/380 kV substations
- buses of one voltage a line links over less than --join-km (0.5 km) are
  one bus: OSM draws substations as several buses with short stubs
- lines through pass-through buses (no load, generator or transformer) are
  joined into one line per circuit (--keep-pass-through keeps them)
- transformer reactances: eGon stores u_k / s_nom (1 MVA base); we use u_k
  on the transformer's rating, plus a small resistance
- buses with at least PV_MIN_MW of controllable capacity hold their voltage
- one machine per bus and technology, divided after the solution
- each line between two countries is cut at an X-node (boundary point) in
  its middle, where split_igms.py later splits the case into one IGM per country

Writes out/<name>.m (MATPOWER, with the solved voltages) and out/<name>.json
(pandapower), plus out/<name>_buses.csv with coordinates for the GL profile.
"""
import argparse
import json
import os
from pathlib import Path

import numpy as np
import pandapower as pp
import pandas as pd
import scipy.sparse as sp
from scipy.sparse.csgraph import connected_components

DATA = Path(__file__).parent / "data"
# Where the case is written: out/, or $EURIGRID_OUT (make_day.py builds hours side by side).
OUT = Path(os.environ.get("EURIGRID_OUT") or Path(__file__).parent / "out")

RENEWABLE = {"solar", "solar_rooftop", "wind_onshore", "wind_offshore", "run_of_river"}
# carrier -> (technology, MATPOWER genfuel): one machine per bus and technology. cimox makes
# a unit of its own class of hydro, wind, solar and nuclear, and a thermal one of the others.
TECHNOLOGY = {
    "nuclear": ("nuclear", "nuclear"),
    "lignite": ("lignite", "lignite"),
    "coal": ("coal", "coal"),
    "oil": ("oil", "oil"),
    "OCGT": ("gas", "ng"),
    "central_gas_CHP": ("gas", "ng"),
    "industrial_gas_CHP": ("gas", "ng"),
    "biomass": ("biomass", "biomass"),
    "central_biomass_CHP": ("biomass", "biomass"),
    "industrial_biomass_CHP": ("biomass", "biomass"),
    "others": ("other", "other"),
    "reservoir": ("reservoir", "hydro"),
    "run_of_river": ("run of river", "hydro"),
    "wind_onshore": ("wind onshore", "wind"),
    "wind_offshore": ("wind offshore", "wind"),
    "solar": ("solar", "solar"),
    "solar_rooftop": ("solar", "solar"),
}
CONVERTERS = {"wind onshore", "wind offshore", "solar"}
COS_PHI_LOAD = 0.97
COS_PHI_MACHINE = 0.95  # rated power factor of the rotating machines, as add_dy.py's
PV_MIN_MW = 100.0
Q_RANGE = 0.5  # q limits as share of controllable capacity
V_SET = {110: 1.03, 220: 1.03, 380: 1.03}  # one level: stiff transformers make setpoint gaps fight
TRAFO_VKR = 0.3  # percent
LOSS_SHARE = 0.004  # dispatched on top of the load for the losses (about what they come to)
TOLERANCE_MVA = 1e-4  # pandapower's 1e-8 is below round-off for the shortest lines
# German capacity in MW, about the end of 2024 (approximate; check against
# SMARD / Bundesnetzagentur). eGon2035 assumes far more, and its offshore wind
# would need HVDC corridors the AC data does not have.
DE_CAPACITY_TODAY = {
    "wind_offshore": 9_200,
    "wind_onshore": 63_500,
    ("solar", "solar_rooftop"): 99_000,
}


def read(name):
    return pd.read_json(DATA / f"{name}.json")


def timeseries(name):
    z = np.load(DATA / f"{name}.npz")
    return pd.DataFrame(z["values"], index=z["ids"])


def main_island(buses, edges):
    """The buses of the largest island; with an "area" column (synchronous
    area), the largest island of each area."""
    idx = pd.Series(np.arange(len(buses)), index=buses.index)
    r, c = idx[edges.bus0].values, idx[edges.bus1].values
    g = sp.coo_matrix((np.ones(len(r)), (r, c)), shape=(len(buses),) * 2)
    _, lab = connected_components(g, directed=False)
    if "area" not in buses:
        return buses.index[lab == np.bincount(lab).argmax()]
    keep = np.zeros(len(buses), bool)
    for a in buses.area.unique():
        mine = (buses.area == a).values
        keep |= lab == np.bincount(lab[mine]).argmax()
    return buses.index[keep]


def load_inputs(hour):
    bus = read("bus").set_index("bus_id")
    bus = bus[bus.carrier == "AC"]
    line = read("line")
    trafo = read("transformer")
    keep = main_island(bus, pd.concat([line, trafo])[["bus0", "bus1"]])
    bus = bus.loc[keep].assign(area="Continental", osm=False)
    line = line[line.bus0.isin(keep) & line.bus1.isin(keep)]
    trafo = trafo[trafo.bus0.isin(keep) & trafo.bus1.isin(keep)]

    load = read("load")
    load = load[load.bus.isin(keep) & (load.carrier == "AC")].copy()
    lts = timeseries("load_timeseries")
    load["p"] = lts[hour].reindex(load.load_id).fillna(0.0).values

    gen = read("generator")
    gen = gen[gen.bus.isin(keep)][["generator_id", "bus", "carrier", "p_nom"]].copy()
    gts = timeseries("generator_timeseries")
    avail = gts[hour].reindex(gen.generator_id)
    gen["avail"] = np.where(
        gen.carrier.isin(RENEWABLE), avail.fillna(0.0).values * gen.p_nom, gen.p_nom
    )
    # gas plants are links from the gas network into the AC bus
    link = read("link")
    link = link[link.bus1.isin(keep) & ~link.bus0.isin(keep) & (link.p_nom > 0)]
    link = link[link.carrier.isin(["OCGT", "central_gas_CHP", "industrial_gas_CHP"])]
    gas = pd.DataFrame({
        "generator_id": -link.link_id.values,
        "bus": link.bus1.values,
        "carrier": link.carrier.values,
        "p_nom": (link.p_nom * link.efficiency).values,
    })
    gas["avail"] = gas.p_nom
    gen = pd.concat([gen, gas], ignore_index=True)
    gen = gen[gen.p_nom > 0]
    gen["country"] = gen.bus.map(bus.country)
    load["country"] = load.bus.map(bus.country)
    for carriers, mw in DE_CAPACITY_TODAY.items():
        carriers = [carriers] if isinstance(carriers, str) else list(carriers)
        m = (gen.country == "DE") & gen.carrier.isin(carriers)
        f = mw / gen.loc[m, "p_nom"].sum()
        gen.loc[m, ["p_nom", "avail"]] *= f
        print(f"DE {'+'.join(carriers)} scaled by {f:.2f} to {mw} MW")
    return bus, line, trafo, load, gen


def fold_low_voltage(bus, line, trafo, load, gen, min_kv):
    """Drop buses below min_kv: each connected low-voltage area's loads and
    generators move to the high-voltage ends of its transformers, split by
    transformer rating."""
    low = bus.index[bus.v_nom < min_kv]
    if len(low) == 0:
        return bus, line, trafo, load, gen
    low_lines = line[line.bus0.isin(low)]
    idx = pd.Series(np.arange(len(low)), index=low)
    r, c = idx[low_lines.bus0].values, idx[low_lines.bus1].values
    g = sp.coo_matrix((np.ones(len(r)), (r, c)), shape=(len(low),) * 2)
    _, area = connected_components(g, directed=False)
    area = pd.Series(area, index=low)

    t = trafo.copy()
    t["lv"] = np.where(t.bus0.isin(low), t.bus0, t.bus1)
    t["hv"] = np.where(t.bus0.isin(low), t.bus1, t.bus0)
    t = t[t.lv.isin(low) & ~t.hv.isin(low)]
    t["area"] = area[t.lv].values
    w = t.groupby(["area", "hv"]).s_nom.sum()
    w = (w / w.groupby(level="area").transform("sum")).rename("w").reset_index()

    def move(df, scaled):
        on_low = df.bus.isin(low)
        df_low = df[on_low].assign(area=area[df.bus[on_low]].values)
        lost = (~df_low.area.isin(w.area)).sum()
        moved = df_low.merge(w, on="area")
        for col in scaled:
            moved[col] = moved[col] * moved.w
        moved["bus"] = moved.hv
        return pd.concat([df[~on_low], moved[df.columns]], ignore_index=True), lost

    load, lost_l = move(load, ["p"])
    gen, lost_g = move(gen, ["p_nom", "avail"])
    print(f"folded {len(low)} buses below {min_kv} kV into {w.hv.nunique()} substations "
          f"({area.nunique()} areas; {lost_l} loads, {lost_g} generators in areas without a transformer dropped)")
    keep = bus.index[bus.v_nom >= min_kv]
    line = line[line.bus0.isin(keep)]
    trafo = trafo[trafo.bus0.isin(keep) & trafo.bus1.isin(keep)]
    # parts held together only by the folded level fall away
    main = main_island(bus.loc[keep], pd.concat([line, trafo])[["bus0", "bus1"]])
    dropped = load[~load.bus.isin(main)].p.sum()
    print(f"  {len(keep) - len(main)} buses cut off by the fold dropped, with {dropped:.0f} MW of load")
    return (bus.loc[main], line[line.bus0.isin(main)],
            trafo[trafo.bus0.isin(main) & trafo.bus1.isin(main)],
            load[load.bus.isin(main)], gen[gen.bus.isin(main)])


def join_close_buses(bus, line, trafo, load, gen, km):
    """Join buses of one voltage that a line shorter than `km` links, its ends
    also that close as the crow flies: OSM often draws one substation as several buses with short
    stubs between them. The lines between them go; each group keeps one bus
    (the one with the most lines), whose coordinates it takes."""
    if km <= 0:
        return bus, line, trafo, load, gen
    coslat = np.cos(np.radians(bus.y.mean()))
    dx = (bus.x[line.bus0].values - bus.x[line.bus1].values) * coslat
    dy = bus.y[line.bus0].values - bus.y[line.bus1].values
    short = line[(np.hypot(dx, dy) * 111.2 < km) & (line.length < km)]
    idx = pd.Series(np.arange(len(bus)), index=bus.index)
    r, c = idx[short.bus0].values, idx[short.bus1].values
    g = sp.coo_matrix((np.ones(len(r)), (r, c)), shape=(len(bus),) * 2)
    _, lab = connected_components(g, directed=False)
    degree = pd.concat([line.bus0, line.bus1]).value_counts().reindex(bus.index, fill_value=0)
    # most lines first; on a tie the lower id, so the choice does not depend
    # on what else is in the tables
    rep = (pd.DataFrame({"lab": lab, "deg": degree.values, "id": bus.index}, index=bus.index)
           .sort_values(["deg", "id"], ascending=[False, True]).groupby("lab").head(1))
    rep_of = pd.Series(rep.index, index=rep.lab.values)
    to = pd.Series(rep_of[lab].values, index=bus.index)
    line = line.assign(bus0=to[line.bus0].values, bus1=to[line.bus1].values)
    line = line[line.bus0 != line.bus1]
    trafo = trafo.assign(bus0=to[trafo.bus0].values, bus1=to[trafo.bus1].values)
    load = load.assign(bus=to[load.bus].values)
    gen = gen.assign(bus=to[gen.bus].values)
    kept = bus.loc[sorted(set(to.values))]
    print(f"joined buses closer than {km} km: {len(bus)} become {len(kept)}, "
          f"{len(short)} short lines dropped")
    return kept, line, trafo, load, gen


def merge_pass_through(bus, line, trafo, load, gen):
    """Join the lines through buses that only pass power on: no load, no
    generator, no transformer, and lines to exactly two other buses. With as
    many circuits on each side, circuit by circuit (paired by rating): series
    impedances and charging add up, the rating is the lower one. Otherwise the
    two parallel groups in series, as min(n, m) equal circuits. Repeats until
    none is left, so a chain of junctions becomes one line per circuit."""
    keep = set(load.bus) | set(gen.bus) | set(trafo.bus0) | set(trafo.bus1)
    cols = ["line_id", "bus0", "bus1", "r", "x", "b", "s_nom", "length", "v_nom"]
    lines = {r.line_id: r for r in line[cols].itertuples(index=False)}
    at = {}
    for lid, l in lines.items():
        at.setdefault(l.bus0, set()).add(lid)
        at.setdefault(l.bus1, set()).add(lid)
    merged_buses = 0
    queue = [b for b in at if b not in keep]
    while queue:
        b = queue.pop()
        ids = at.get(b)
        if b in keep or not ids:
            continue
        sides = {}
        for lid in ids:
            l = lines[lid]
            other = l.bus1 if l.bus0 == b else l.bus0
            sides.setdefault(other, []).append(lid)
        if len(sides) != 2 or b in sides:
            continue
        (a, la), (c, lc) = sides.items()
        if len(la) == len(lc):
            la.sort(key=lambda i: lines[i].s_nom)
            lc.sort(key=lambda i: lines[i].s_nom)
            joined = []
            for i, j in zip(la, lc):
                li, lj = lines.pop(i), lines.pop(j)
                joined.append(li._replace(
                    line_id=min(i, j), bus0=a, bus1=c, r=li.r + lj.r, x=li.x + lj.x,
                    b=li.b + lj.b, s_nom=min(li.s_nom, lj.s_nom), length=li.length + lj.length,
                ))
        else:
            # n circuits on one side, m on the other: the exact series of the
            # two parallel groups, as min(n, m) equal circuits
            def group(ids):
                z = 1 / sum(1 / complex(lines[i].r, lines[i].x) for i in ids)
                return z, sum(lines[i].b for i in ids), sum(lines[i].s_nom for i in ids)
            (za, ba, sa), (zc, bc, sc) = group(la), group(lc)
            k = min(len(la), len(lc))
            z, bsum, smax = za + zc, ba + bc, min(sa, sc)
            first = lines[min(la + lc)]
            length = lines[la[0]].length + lines[lc[0]].length
            for i in la + lc:
                del lines[i]
            joined = [
                first._replace(line_id=lid, bus0=a, bus1=c, r=z.real * k, x=z.imag * k,
                               b=bsum / k, s_nom=smax / k, length=length)
                for lid in sorted(la + lc)[:k]
            ]
        for i in la:
            at[a].discard(i)
        for j in lc:
            at[c].discard(j)
        for new in joined:
            lines[new.line_id] = new
            at[a].add(new.line_id)
            at[c].add(new.line_id)
        del at[b]
        merged_buses += 1
        queue += [a, c]
    out = pd.DataFrame(list(lines.values()), columns=cols)
    kept = bus.index[bus.index.isin(at.keys()) | bus.index.isin(keep)]
    print(f"merged lines through {merged_buses} pass-through buses: "
          f"{len(line)} lines become {len(out)}, {len(bus)} buses become {len(kept)}")
    return bus.loc[kept], out


def add_x_nodes(bus, line, trafo):
    """Cut each line between two countries in half at an X-node, the boundary
    point where the two TSOs' models meet (as in ENTSO-E's boundary set): a
    bus of country "X" at the midpoint, each half with half the line's
    impedance and charging, its own country's end first."""
    cross = line[bus.country[line.bus0].values != bus.country[line.bus1].values]
    t_cross = trafo[bus.country[trafo.bus0].values != bus.country[trafo.bus1].values]
    if len(t_cross):
        raise SystemExit(f"{len(t_cross)} transformers between two countries: no boundary for those")
    if cross.empty:
        return bus.assign(border=""), line
    # lines between eGon's aggregated foreign nodes keep no charging (build): nor do their halves
    aggregated = (bus.country != "DE") & ~bus.osm.astype(bool)
    xid = np.arange(len(cross)) + int(bus.index.max()) + 1
    c0, c1 = bus.country[cross.bus0].values, bus.country[cross.bus1].values
    xbus = pd.DataFrame({
        "country": "X",
        "border": ["-".join(sorted(p)) for p in zip(c0, c1)],
        "v_nom": cross.v_nom.values,
        "x": (bus.x[cross.bus0].values + bus.x[cross.bus1].values) / 2,
        "y": (bus.y[cross.bus0].values + bus.y[cross.bus1].values) / 2,
        "area": bus.area[cross.bus0].values,
        "osm": ~(aggregated[cross.bus0].values & aggregated[cross.bus1].values),
    }, index=pd.Index(xid, name=bus.index.name))
    half = dict(r=cross.r.values / 2, x=cross.x.values / 2, b=cross.b.values / 2,
                length=cross.length.values / 2)
    first = cross.assign(bus1=xid, **half)
    second = cross.assign(line_id=np.arange(len(cross)) + int(line.line_id.max()) + 1,
                          bus0=cross.bus1.values, bus1=xid, **half)
    line = pd.concat([line.drop(cross.index), first, second], ignore_index=True)
    bus = pd.concat([bus.assign(border=""), xbus])
    print(f"cut {len(cross)} lines between countries at X-nodes, "
          f"{xbus.border.nunique()} borders")
    return bus, line


def zones(df, bus):
    """Each row's balancing zone: its country, and its synchronous area too
    where the country lies in two (Denmark)."""
    area = df.bus.map(bus.area)
    split = bus.groupby("country").area.nunique()
    two = df.country.map(split).fillna(1).values > 1
    return df.country.where(~two, df.country + " " + area)


def dispatch(load, gen, bus):
    """Set gen.p: renewables first, then the rest pro rata, per country (and
    synchronous area), each one's demand raised by LOSS_SHARE so that the
    slack takes little and its place matters little. A country without
    generation (Luxembourg) is supplied by the largest country of its area
    (Germany, as Amprion does); so is what a country's generation cannot
    cover (Estonia, whose oil-shale plants powerplantmatching lacks)."""
    gen["p"] = 0.0
    lz, gz = zones(load, bus), zones(gen, bus)
    gen["zone"] = gz.values
    demand = load.p.groupby(lz.values).sum() * (1 + LOSS_SHARE)
    area_of = pd.concat([pd.Series(load.bus.map(bus.area).values, index=lz.values),
                         pd.Series(gen.bus.map(bus.area).values, index=gz.values)])
    area_of = area_of[~area_of.index.duplicated()]
    host = {a: demand[demand.index.isin(area_of.index[area_of == a])].idxmax() for a in area_of.unique()}
    for zone in sorted(set(demand.index) - set(gz)):
        h = host[area_of[zone]]
        print(f"{zone}: load {demand[zone]:8.0f} MW  no generation: supplied from {h}")
        demand[h] += demand.pop(zone)
    ren_all = gen.carrier.isin(RENEWABLE)
    cap = gen.avail.where(ren_all, gen.p_nom).groupby(gz.values).sum()
    for zone in sorted(demand.index):
        h = host[area_of[zone]]
        short = demand[zone] - cap.get(zone, 0.0)
        if zone != h and short > 0:
            print(f"{zone}: generation short by {short:.0f} MW: supplied from {h}")
            demand[zone] -= short
            demand[h] += short
    for country, g in gen.groupby("zone"):
        d = demand.get(country, 0.0)
        ren = g.carrier.isin(RENEWABLE)
        ren_avail = g.loc[ren, "avail"].sum()
        ren_share = min(1.0, d / ren_avail) if ren_avail > 0 else 0.0
        gen.loc[g.index[ren], "p"] = g.loc[ren, "avail"] * ren_share
        rest = d - ren_avail * ren_share
        ctl = g.loc[~ren, "p_nom"].sum()
        if rest > 0 and ctl > 0:
            gen.loc[g.index[~ren], "p"] = g.loc[~ren, "p_nom"] * min(1.0, rest / ctl)
        print(f"{country}: demand {d:8.0f} MW  renewables {ren_avail * ren_share:8.0f}"
              f" of {ren_avail:8.0f}  other {max(rest, 0):8.0f} of {ctl:8.0f}")


def build(bus, line, trafo, load, gen, cos_phi=COS_PHI_LOAD):
    kv = sorted(bus.v_nom.unique().astype(int))
    net = pp.create_empty_network(name=f"Germany {kv[0]}-{kv[-1]} kV (eGon2035 grid)", f_hz=50.0)
    pbus = {}
    for bid, b in bus.iterrows():
        pbus[bid] = pp.create_bus(
            net, vn_kv=b.v_nom,
            name=f"{b.country} {b.border + ' ' if b.get('border') else ''}{bid} {int(b.v_nom)}",
            geodata=(b.x, b.y), zone=b.country, index=int(bid),
        )
    # eGon's aggregated foreign nodes, not the countries from OSM
    abroad = (bus.country != "DE") & ~bus.osm.astype(bool)
    for _, l in line.iterrows():
        km = max(l.length, 0.01)
        # lines between aggregated foreign nodes are equivalents hundreds of
        # km long; their charging (GVar) would swamp the case
        b = 0.0 if abroad[l.bus0] and abroad[l.bus1] else l.b
        pp.create_line_from_parameters(
            net, pbus[l.bus0], pbus[l.bus1], length_km=km,
            r_ohm_per_km=l.r / km, x_ohm_per_km=l.x / km,
            c_nf_per_km=b / (2 * np.pi * 50) * 1e9 / km,
            max_i_ka=l.s_nom / (np.sqrt(3) * l.v_nom),
            name=f"line {l.line_id}", index=int(l.line_id),
        )
    for _, t in trafo.iterrows():
        hv, lv = (t.bus0, t.bus1) if bus.v_nom[t.bus0] >= bus.v_nom[t.bus1] else (t.bus1, t.bus0)
        vk = t.x * t.s_nom * 100
        pp.create_transformer_from_parameters(
            net, pbus[hv], pbus[lv], sn_mva=t.s_nom,
            vn_hv_kv=bus.v_nom[hv], vn_lv_kv=bus.v_nom[lv],
            vk_percent=vk, vkr_percent=TRAFO_VKR, pfe_kw=0.0, i0_percent=0.0,
            name=f"trafo {t.trafo_id}", index=int(t.trafo_id),
        )
    tan_phi = np.tan(np.arccos(cos_phi))
    fixed = load.carrier.isin(["DC", "pump"])  # a snapshot's HVDC ends and pumps: no reactive power
    for b, p in load[~fixed].groupby("bus").p.sum().items():
        pp.create_load(net, pbus[b], p_mw=p, q_mvar=p * tan_phi, name=f"load {b}")
    for (b, c), p in load[fixed].groupby(["bus", "carrier"]).p.sum().items():
        pp.create_load(net, pbus[b], p_mw=p, q_mvar=0.0, name=f"{c} {b}")

    # one machine per bus for the solution (split_machines divides it by technology
    # afterwards): controllable buses hold voltage
    ren = gen.carrier.isin(RENEWABLE)
    ctl_cap = gen[~ren].groupby("bus").p_nom.sum()
    pv_buses = set(ctl_cap[ctl_cap >= PV_MIN_MW].index)
    for b, g in gen.groupby("bus"):
        name = ", ".join(sorted(g.carrier.unique()))
        p = g.p.sum()
        if b in pv_buses:
            # eGon's foreign nodes stand for a whole country: wide reactive range
            q = g.p_nom.sum() if abroad[b] else Q_RANGE * ctl_cap[b]
            pp.create_gen(
                net, pbus[b], p_mw=p, vm_pu=V_SET.get(int(bus.v_nom[b]), 1.03),
                sn_mva=g.p_nom.sum(), max_q_mvar=q, min_q_mvar=-q,
                max_p_mw=g.p_nom.sum(), min_p_mw=0.0, name=name,
            )
        elif g.p_nom.sum() > 0:
            # at 0 MW too (solar at night): the same machines every hour, so that the
            # hours of a day (make_day.py) share their equipment and its ids; none
            # without any capacity, which would be a condenser
            pp.create_sgen(net, pbus[b], p_mw=p, q_mvar=0.0, sn_mva=g.p_nom.sum(), name=name)

    # slack: the German 380 kV PV bus with the most controllable capacity;
    # in each other synchronous area, its PV bus with the most
    slacks = []
    for a in bus.area.unique():
        cand = [b for b in pv_buses if bus.area[b] == a]
        if a == "Continental":
            cand = [b for b in cand if bus.country[b] == "DE" and bus.v_nom[b] == 380]
        slack = max(cand, key=lambda b: ctl_cap[b])
        gi = net.gen.index[net.gen.bus == pbus[slack]][0]
        net.gen.loc[gi, "slack"] = True
        slacks.append(f"{slack} ({a})" if len(bus.area.unique()) > 1 else str(slack))
    print(f"buses {len(net.bus)}, lines {len(net.line)}, trafos {len(net.trafo)}, "
          f"loads {len(net.load)}, PV gens {len(net.gen)}, sgens {len(net.sgen)}, slack bus {', '.join(slacks)}")
    return net


def split_machines(net, gen):
    """Divide each bus's machine in the solved net into one per technology, the
    bus's injection and so the solution unchanged. Where the bus holds voltage,
    its controllable technologies do, and share its reactive power and limits,
    and what the solution added to the schedule (the slack), by capacity; wind,
    solar and run of river feed in their schedule at no reactive power, as
    every machine does elsewhere."""
    unknown = set(gen.carrier) - set(TECHNOLOGY)
    if unknown:
        raise ValueError(f"no technology for carriers {sorted(unknown)}")
    g = gen.assign(tech=gen.carrier.map(lambda c: TECHNOLOGY[c][0]),
                   fuel=gen.carrier.map(lambda c: TECHNOLOGY[c][1]),
                   ctl=~gen.carrier.isin(RENEWABLE))
    tech = g.groupby(["bus", "tech"], as_index=False).agg(
        fuel=("fuel", "first"), ctl=("ctl", "first"), p=("p", "sum"), p_nom=("p_nom", "sum"))
    tech = tech[tech.p_nom > 0]
    held = net.gen.join(net.res_gen[["p_mw", "q_mvar"]], rsuffix="_solved").set_index("bus")
    before = pd.concat([held.p_mw_solved, net.sgen.set_index("bus").p_mw]).groupby(level=0).sum()
    net.gen.drop(net.gen.index, inplace=True)
    net.sgen.drop(net.sgen.index, inplace=True)
    res_gen, res_sgen = {}, {}
    for b, ts in tech.groupby("bus"):
        h = held.loc[b] if b in held.index else None
        holds = ts.ctl & (h is not None)
        cap = ts.p_nom[holds].sum()
        largest = ts.p_nom[holds].idxmax() if holds.any() else None
        for i, t in ts.iterrows():
            sn = t.p_nom if t.tech in CONVERTERS else t.p_nom / COS_PHI_MACHINE
            kw = dict(sn_mva=sn, name=f"{t.tech} {b}", fuel=t.fuel)
            if holds[i]:
                share = t.p_nom / cap
                p = t.p + share * (h.p_mw_solved - ts.p.sum())
                # pandapower takes one slack machine a bus
                k = pp.create_gen(
                    net, b, p_mw=p, vm_pu=h.vm_pu, slack=bool(h.slack) and i == largest,
                    max_q_mvar=share * h.max_q_mvar, min_q_mvar=share * h.min_q_mvar,
                    max_p_mw=t.p_nom, min_p_mw=0.0, **kw)
                res_gen[k] = dict(p_mw=p, q_mvar=share * h.q_mvar, va_degree=net.res_bus.va_degree[b],
                                  vm_pu=net.res_bus.vm_pu[b])
            else:
                k = pp.create_sgen(net, b, p_mw=t.p, q_mvar=0.0, max_p_mw=t.p_nom, **kw)
                res_sgen[k] = dict(p_mw=t.p, q_mvar=0.0)
    net.res_gen = pd.DataFrame.from_dict(res_gen, orient="index")
    net.res_sgen = pd.DataFrame.from_dict(res_sgen, orient="index")
    after = pd.concat([net.res_gen.p_mw.groupby(net.gen.bus).sum(),
                       net.sgen.groupby("bus").p_mw.sum()]).groupby(level=0).sum()
    off = after.sub(before, fill_value=0.0).abs().max()
    if off > 1e-6:
        raise AssertionError(f"splitting the machines moved a bus's injection by {off:g} MW")
    print(f"machines by technology: {len(net.gen)} holding voltage, {len(net.sgen)} not")


def write_matpower(net, path, base_mva=100.0):
    """Write the solved net as a MATPOWER case (bus numbers = eGon bus ids)."""
    rb = net.res_bus
    countries = sorted(net.bus.zone.unique(), key=lambda c: (c != "DE", c))
    area = {c: i + 1 for i, c in enumerate(countries)}
    pd_ = net.load.groupby("bus").p_mw.sum()
    qd_ = net.load.groupby("bus").q_mvar.sum()
    btype = pd.Series(1, index=net.bus.index)
    btype[net.gen.bus[~net.gen.slack]] = 2
    btype[net.gen.bus[net.gen.slack]] = 3
    bus_rows, names = [], []
    for i, b in net.bus.iterrows():
        bus_rows.append(
            f"\t{i}\t{btype[i]}\t{pd_.get(i, 0.0):.4f}\t{qd_.get(i, 0.0):.4f}\t0\t0\t{area[b.zone]}"
            f"\t{rb.vm_pu[i]:.6f}\t{rb.va_degree[i]:.6f}\t{b.vn_kv:g}\t1\t1.1\t0.9;"
        )
        names.append(f"\t'{b['name']}';")
    gen_rows, fuel = [], []
    for i, g in net.gen.iterrows():
        r = net.res_gen.loc[i]
        gen_rows.append(
            f"\t{g.bus}\t{r.p_mw:.4f}\t{r.q_mvar:.4f}\t{g.max_q_mvar:.4f}\t{g.min_q_mvar:.4f}"
            f"\t{g.vm_pu:.4f}\t{g.sn_mva:.4f}\t1\t{g.max_p_mw:.4f}\t0;"
        )
        fuel.append(f"\t'{g.fuel}';")
    # MATPOWER has a bus hold the setpoint of its last machine: all of a bus state the same
    v_set = net.gen.groupby("bus").vm_pu.first()
    for i, g in net.sgen.iterrows():
        gen_rows.append(
            f"\t{g.bus}\t{g.p_mw:.4f}\t0\t0\t0\t{v_set.get(g.bus, 1.0):.4f}\t{g.sn_mva:.4f}\t1\t{g.max_p_mw:.4f}\t0;"
        )
        fuel.append(f"\t'{g.fuel}';")
    # Each branch's flow as solved, MW and Mvar into it at each end (MATPOWER's PF QF PT QT), so
    # that the CGMES SV holds flows at line and transformer ends too, not only at injections.
    br = []
    rl, rt = net.res_line, net.res_trafo
    for i, l in net.line.iterrows():
        v = net.bus.vn_kv[l.from_bus]
        zb = v * v / base_mva
        km = l.length_km
        b = 2 * np.pi * net.f_hz * l.c_nf_per_km * 1e-9 * km
        rate = np.sqrt(3) * v * l.max_i_ka
        br.append(
            f"\t{l.from_bus}\t{l.to_bus}\t{l.r_ohm_per_km * km / zb:.8f}\t{l.x_ohm_per_km * km / zb:.8f}"
            f"\t{b * zb:.8f}\t{rate:.1f}\t{rate:.1f}\t{rate:.1f}\t0\t0\t1\t-360\t360"
            f"\t{rl.p_from_mw[i]:.4f}\t{rl.q_from_mvar[i]:.4f}\t{rl.p_to_mw[i]:.4f}\t{rl.q_to_mvar[i]:.4f};"
        )
    for i, t in net.trafo.iterrows():
        x = t.vk_percent / 100 * base_mva / t.sn_mva
        r = t.vkr_percent / 100 * base_mva / t.sn_mva
        x = np.sqrt(x * x - r * r)
        br.append(
            f"\t{t.hv_bus}\t{t.lv_bus}\t{r:.8f}\t{x:.8f}\t0\t{t.sn_mva:.1f}\t{t.sn_mva:.1f}"
            f"\t{t.sn_mva:.1f}\t1\t0\t1\t-360\t360"
            f"\t{rt.p_hv_mw[i]:.4f}\t{rt.q_hv_mvar[i]:.4f}\t{rt.p_lv_mw[i]:.4f}\t{rt.q_lv_mvar[i]:.4f};"
        )
    nl = "\n"
    text = f"""function mpc = {Path(path).stem}
% {net.name}
% Built by eurigrid/build_case.py from the eGon2035 eTraGo grid (Open Energy Platform).
% Data: open_eGo project, derived from OpenStreetMap (ODbL). Bus numbers are eGon bus ids.
mpc.version = '2';
mpc.baseMVA = {base_mva:g};

%% bus_i type Pd Qd Gs Bs area Vm Va baseKV zone Vmax Vmin
mpc.bus = [
{nl.join(bus_rows)}
];

%% bus Pg Qg Qmax Qmin Vg mBase status Pmax Pmin
mpc.gen = [
{nl.join(gen_rows)}
];

%% fbus tbus r x b rateA rateB rateC ratio angle status angmin angmax Pf Qf Pt Qt
mpc.branch = [
{nl.join(br)}
];

mpc.bus_name = {{
{nl.join(names)}
}};

mpc.genfuel = {{
{nl.join(fuel)}
}};
"""
    Path(path).write_text(text)


def solve(net, steps=6):
    """Newton from a flat start fails with setpoints above ~1.01, though the
    case solves: start at 1.0 and raise the setpoints step by step, then
    enforce the generators' reactive limits."""
    target = net.gen.vm_pu.copy()
    kw = dict(algorithm="nr", max_iteration=30, tolerance_mva=TOLERANCE_MVA)
    net.gen.vm_pu = 1.0
    pp.runpp(net, init="flat", enforce_q_lims=False, **kw)
    for a in np.linspace(0, 1, steps + 1)[1:]:
        net.gen.vm_pu = 1.0 + a * (target - 1.0)
        pp.runpp(net, init="results", enforce_q_lims=False, **kw)
    pp.runpp(net, init="results", enforce_q_lims=True, **kw)
    at_limit = (net.res_gen.q_mvar >= net.gen.max_q_mvar - 1e-3) | (net.res_gen.q_mvar <= net.gen.min_q_mvar + 1e-3)
    print(f"solved; {at_limit.sum()} of {len(net.gen)} generators at a reactive limit")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hour", type=int, default=None, help="hour of year (0-8759)")
    ap.add_argument("--name", default="de_hv")
    ap.add_argument("--countries", default="",
                    help="neighbours whose 220/380 kV grids come from OSM in place of eGon's "
                         "aggregated nodes, comma-separated (AT,CH)")
    ap.add_argument("--join-km", type=float, default=0.5,
                    help="join buses of one voltage a line links over less than this (0: never)")
    ap.add_argument("--keep-pass-through", action="store_true",
                    help="keep buses that only join lines (merged by default)")
    ap.add_argument("--min-kv", type=float, default=110, help="fold buses below this voltage into their transformers")
    ap.add_argument("--snapshot", default=None, metavar="TIME",
                    help="a real hour, UTC (2025-11-19T17:00Z): measured load, generation by type and "
                         "exchanges in place of eGon2035's (snapshot.py); needs all neighbours in --countries")
    args = ap.parse_args()
    if args.snapshot:
        if args.hour is not None:
            ap.error("--hour and --snapshot exclude each other")
        import snapshot
        snap = snapshot.Snapshot(snapshot.parse_time(args.snapshot))
        args.hour = snapshot.egon_hour(snap.t)
        print(f"snapshot of {snap.t:%Y-%m-%d %H:%M}Z")

    lts = timeseries("load_timeseries")
    total = lts.sum(axis=0)
    hour = args.hour if args.hour is not None else int((total - total.median()).abs().idxmin())
    print(f"hour {hour}: total eGon AC load {total[hour]:.0f} MW "
          f"(year min {total.min():.0f}, median {total.median():.0f}, max {total.max():.0f})")

    bus, line, trafo, load, gen = load_inputs(hour)
    if args.countries:
        from countries import add_countries
        bus, line, trafo, load, gen = add_countries(args.countries.split(","), bus, line, trafo, load, gen)
    if args.snapshot:
        high = bus[bus.v_nom >= max(220, args.min_kv)]
        ties = pd.concat([line, trafo])[["bus0", "bus1"]]
        held = main_island(high, ties[ties.bus0.isin(high.index) & ties.bus1.isin(high.index)])
        load, gen = snapshot.add_equipment(bus, load, gen, held)
    bus, line, trafo, load, gen = fold_low_voltage(bus, line, trafo, load, gen, args.min_kv)
    bus, line, trafo, load, gen = join_close_buses(bus, line, trafo, load, gen, args.join_km)
    if not args.keep_pass_through:
        bus, line = merge_pass_through(bus, line, trafo, load, gen)
    bus, line = add_x_nodes(bus, line, trafo)
    if args.snapshot:
        load, gen, table, borders = snapshot.dispatch(snap, load, gen, bus, zones)
    else:
        dispatch(load, gen, bus)
    net = build(bus, line, trafo, load, gen, 1.0 if args.snapshot else COS_PHI_LOAD)

    solve(net)
    if args.snapshot:
        zone_of = zones(pd.DataFrame({"bus": bus.index, "country": bus.country.values}), bus)
        zone_of.index = bus.index
        snapshot.trim_losses(net, bus, table, load, zone_of,
                             lambda: pp.runpp(net, init="results", enforce_q_lims=True, algorithm="nr",
                                              max_iteration=30, tolerance_mva=TOLERANCE_MVA))
    vm = net.res_bus.vm_pu
    print(f"converged; vm {vm.min():.3f}..{vm.max():.3f}, slack p {net.res_gen.p_mw[net.gen.slack].sum():.0f} MW, "
          f"losses {net.res_line.pl_mw.sum() + net.res_trafo.pl_mw.sum():.0f} MW")
    print(f"line loading > 100 %: {(net.res_line.loading_percent > 100).sum()}, "
          f"trafo > 100 %: {(net.res_trafo.loading_percent > 100).sum()}")

    split_machines(net, gen)

    OUT.mkdir(exist_ok=True)
    if args.snapshot:
        snapshot.compare_borders(net, bus, borders, OUT / f"{args.name}_borders.csv")
    pp.to_json(net, OUT / f"{args.name}.json")
    write_matpower(net, OUT / f"{args.name}.m")
    bus[["country", "v_nom", "x", "y", "border"]].to_csv(OUT / f"{args.name}_buses.csv")
    countries = sorted(net.bus.zone.unique(), key=lambda c: (c != "DE", c))
    (OUT / f"{args.name}_meta.json").write_text(json.dumps({
        "hour": hour,
        **({"snapshot": f"{snap.t:%Y-%m-%dT%H:%MZ}",
            "dc_buses": sorted(int(b) for b in load.bus[load.carrier == "DC"].unique())} if args.snapshot else {}),
        # MATPOWER area number (cimox: SubGeographicalRegion "Area <n>") -> country, as write_matpower numbers them
        "areas": {str(i + 1): c for i, c in enumerate(countries)},
    }))


if __name__ == "__main__":
    main()
