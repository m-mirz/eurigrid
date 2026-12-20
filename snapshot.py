"""A real hour in place of eGon2035's: each country's measured load, generation
by type and exchanges (see fetch_snapshot.py), for build_case.py --snapshot.

- A country's load is the measured one, its spread over the buses as without
  a snapshot. Measured loads include the grid's losses, so the buses draw that
  less the losses the case itself has in the country (trim_losses).
- Its generation is what closes its balance: load, pumping and measured net
  export. The measured types set the mix, all scaled by one factor to that sum
  (printed: far from 1, the sources disagree), each type pro rata to capacity.
- HVDC links between synchronous areas and within the continent are a fixed
  load at one end and a negative one at the other, at the measured flow.
- Sweden's and Norway's load and generation lie in their bidding zones as
  eSett measured them, and Denmark's are split so between its two areas: most
  Swedish and Norwegian power flows from one zone to another.
- The loads draw no reactive power: the measured peaks at the cos phi of the
  median case would ask more of the generators than their limits allow, and
  in reality capacitors in the grids below cover most of it.
- The flows on the AC borders are no input: compare_borders sets the solved
  ones against the measured.
- eGon2035 has no German coal or lignite plants left: Germany's plants other
  than wind, solar, biomass and run of river come from powerplantmatching.
"""
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from countries import COUNTRIES, nearest, plants_of, read
from fetch_snapshot import BIDDING_ZONES, fetch

NAMES = {c["name"]: k for k, c in COUNTRIES.items()} | {
    "Germany": "DE", "Czech Republic": "CZ", "Bosnia-Herzegovina": "BA"}
# measured type -> group of carriers
TYPES = {
    "Nuclear": "nuclear", "Fossil brown coal / lignite": "lignite", "Fossil hard coal": "coal",
    "Fossil oil": "oil", "Fossil oil shale": "oil", "Fossil gas": "gas", "Fossil coal-derived gas": "gas",
    "Biomass": "biomass", "Fossil peat": "biomass", "Hydro Run-of-River": "run of river",
    "Hydro water reservoir": "reservoir", "Hydro pumped storage": "reservoir",
    "Wind onshore": "wind onshore", "Wind offshore": "wind offshore", "Solar": "solar",
    "Others": "other", "Other renewables": "other", "Waste": "other", "Geothermal": "other", "Battery": "other",
}
ELEXON = {"NUCLEAR": "nuclear", "COAL": "coal", "OIL": "oil", "CCGT": "gas", "OCGT": "gas", "BIOMASS": "biomass",
          "NPSHYD": "run of river", "PS": "reservoir", "WIND": "wind", "OTHER": "other"}
GROUP = {
    "nuclear": "nuclear", "lignite": "lignite", "coal": "coal", "oil": "oil", "OCGT": "gas",
    "central_gas_CHP": "gas", "industrial_gas_CHP": "gas", "biomass": "biomass",
    "central_biomass_CHP": "biomass", "industrial_biomass_CHP": "biomass", "others": "other",
    "reservoir": "reservoir", "run_of_river": "run of river", "wind_onshore": "wind onshore",
    "wind_offshore": "wind offshore", "solar": "solar", "solar_rooftop": "solar",
}
# eSett's types in the Nordic bidding zones
ESETT = {"reservoir": "hydro", "run of river": "hydro", "nuclear": "nuclear", "wind onshore": "wind",
         "wind offshore": "wind", "solar": "solar"}  # the others: thermal
WEATHER = {"wind onshore", "wind offshore", "solar"}
# Elexon's interconnectors: the country at the other end (NI: Moyle, to Northern Ireland)
INTERCONNECTORS = {"INTFR": "FR", "INTIFA2": "FR", "INTELEC": "FR", "INTNED": "NL", "INTNEM": "BE",
                   "INTNSL": "NO", "INTVKL": "DK", "INTEW": "IE", "INTGRNL": "IE", "INTIRL": "NI"}
# the share of a border's flow on HVDC where AC lines cross it too, by capacity
# (approximate); a border no AC line crosses is all HVDC
DC_SHARE = {"DE-DK": 0.15, "DK-SE": 0.30, "ES-FR": 0.60, "FI-SE": 0.42,
            # its AC lines are Northern Ireland's, whose flow is not published
            "GB-IE": 1.0}
IDLE_MW = 0.001
LINK_KM = 60  # a link whose end is farther from a bus of its country is left out
DE_BIG_MW = 200  # German units this large connect at 220 kV or more
EGON_KEPT = {"solar", "solar_rooftop", "wind_onshore", "wind_offshore", "run_of_river",
             "biomass", "central_biomass_CHP", "industrial_biomass_CHP"}
# Estonia's oil-shale plants at Narva, which powerplantmatching lacks
NARVA = dict(lon=28.1, lat=59.35, Capacity=1300.0, carrier="oil")


def parse_time(text):
    t = datetime.fromisoformat(text)
    t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
    return t.replace(minute=0, second=0, microsecond=0)


def egon_hour(t):
    """The hour of eGon's year, for the spread of the load over the buses."""
    return min((t.timetuple().tm_yday - 1) * 24 + t.hour, 8759)


class Snapshot:
    """The measurements of the hour from `t`, in MW."""

    def __init__(self, t):
        self.t = t
        folder = fetch(t.strftime("%Y-%m-%d"))
        self.load, self.mix, self.pumping, seen = {}, {}, {}, {}
        for code in ["DE", *COUNTRIES]:
            power = self._mean(json.loads((folder / f"public_power_{code}.json").read_text()), "production_types")
            mix = pd.Series({k: v for k, v in power.items() if k in TYPES}, dtype=float).clip(lower=0)
            self.mix[code] = mix.groupby(TYPES).sum()
            self.pumping[code] = max(0.0, -power.get("Hydro pumped storage consumption", 0.0))
            if power.get("Load", 0) > 0:
                self.load[code] = power["Load"]
            flows = self._mean(json.loads((folder / f"cbpf_{code}.json").read_text()), "countries")
            for name, gw in flows.items():  # positive: into `code`
                if name in NAMES:
                    seen.setdefault((NAMES[name], code), []).append(gw * 1000)
                    seen.setdefault((code, NAMES[name]), []).append(-gw * 1000)
        # MW from the first country to the second, the mean where both report it
        self.flow = {k: float(np.mean(v)) for k, v in seen.items()}
        self._esett(folder)
        self._elexon(json.loads((folder / "elexon.json").read_text()))

    def _mean(self, doc, key):
        if not doc:
            return {}
        s = np.array(doc["unix_seconds"])
        t0 = self.t.timestamp()
        now = (s >= t0) & (s < t0 + 3600)
        out = {}
        for x in doc.get(key, []):
            v = np.array(x["data"][: len(s)], dtype=float)[now[: len(x["data"])]]
            if np.isfinite(v).any():
                out[x["name"]] = float(np.nanmean(v))
        return out

    def _esett(self, folder):
        """MW by bidding zone: consumption, and generation by type."""
        load, gen = {}, {}
        for zone in BIDDING_ZONES:
            for what, into in (("consumption", load), ("generation", gen)):
                d = pd.DataFrame(json.loads((folder / f"esett_{what}_{zone}.json").read_text()) or [])
                if d.empty:
                    raise SystemExit(f"eSett has no {what} for {zone} on {self.t:%Y-%m-%d}")
                s = pd.to_datetime(d.timestampUTC, utc=True)
                d = d[(s >= self.t) & (s < self.t + pd.Timedelta("1h"))]
                # MWh per interval, whatever its length: the hour's sum is its mean MW
                into[zone] = d.drop(columns=["timestamp", "timestampUTC", "mba"]).astype(float).sum()
        self.zone_load = pd.DataFrame(load).T.total.abs()
        self.zone_gen = pd.DataFrame(gen).T.fillna(0.0).clip(lower=0)

    def zone_shares(self, country, group=None):
        """Each bidding zone's share of its country's load, or of its generation of a group."""
        s = self.zone_load
        if group is not None:
            s = self.zone_gen[ESETT.get(group, "thermal")]
        s = s[s.index.str[:2] == country]
        return s / s.sum() if s.sum() > 0 else None

    def _elexon(self, doc):
        d = pd.DataFrame(doc["data"])
        s = pd.to_datetime(d.startTime, utc=True)
        d = d[(s >= self.t) & (s < self.t + pd.Timedelta("1h"))]
        if d.empty:
            raise SystemExit(f"Elexon has nothing for {self.t}")
        mw = d.groupby("fuelType").generation.mean()
        self.mix["NI"] = self.mix.pop("GB")  # Energy-Charts' "uk"
        self.mix["GB"] = mw[mw.index.isin(ELEXON)].clip(lower=0).groupby(ELEXON).sum()
        self.pumping["GB"] = max(0.0, -mw.get("PS", 0.0))
        into = mw[mw.index.isin(INTERCONNECTORS)].groupby(INTERCONNECTORS).sum()
        for c, v in into.items():
            self.flow[c, "GB"], self.flow["GB", c] = v, -v


def bidding_zone(bus):
    """The bidding zone of each bus in Sweden, Norway and Denmark, the borders
    between them drawn along degrees (approximate)."""
    x, y, c = bus.x.astype(float), bus.y.astype(float), bus.country
    return pd.Series(np.select(
        [c.eq("SE") & (y < 56.9), c.eq("SE") & (y < 61.3), c.eq("SE") & (y < 64.4), c.eq("SE"),
         c.eq("NO") & (y >= 65.2), c.eq("NO") & (y >= 62.0), c.eq("NO") & (y >= 59.9) & (x < 7.9),
         c.eq("NO") & (y < 60.0) & (x < 9.4), c.eq("NO"),
         c.eq("DK") & bus.area.eq("Continental"), c.eq("DK")],
        ["SE4", "SE3", "SE2", "SE1", "NO4", "NO3", "NO5", "NO2", "NO1", "DK1", "DK2"], default=""), index=bus.index)


def source(zone):
    """A balancing zone's key in the measurements: "GB Ireland" is NI."""
    return "NI" if zone == "GB Ireland" else zone.split()[0]


def add_equipment(bus, load, gen, held):
    """German plants as they are today, and a load of 0 MW for each end of an
    HVDC link and for pumping at each pumped-storage plant, to be set by dispatch.
    `held`: the buses the 220 kV level and above holds together, the only ones these go to."""
    missing = set(bus.country.dropna()) - {"DE"} - set(bus.country[bus.osm.astype(bool)])
    if missing:
        raise SystemExit(f"--snapshot needs --countries with {','.join(sorted(missing))} too")
    gen = gen[(gen.country != "DE") | gen.carrier.isin(EGON_KEPT)]
    ends = {c: b for c, b in bus.loc[held].groupby("country")}

    de, big = bus[(bus.country == "DE")], ends["DE"]
    p = plants_of("Germany")
    p = p[~p.carrier.isin(EGON_KEPT)]
    i, _ = nearest(de, p.lon.values, p.lat.values)
    j, _ = nearest(big, p.lon.values, p.lat.values)
    at = np.where(p.Capacity.values >= DE_BIG_MW, big.index.values[j], de.index.values[i])
    new = [pd.DataFrame({"bus": at, "carrier": p.carrier.values, "p_nom": p.Capacity.values, "country": "DE"})]
    if "EE" in ends:
        b = ends["EE"]
        i, _ = nearest(b, [NARVA["lon"]], [NARVA["lat"]])
        new.append(pd.DataFrame({"bus": b.index[i], "carrier": NARVA["carrier"], "p_nom": NARVA["Capacity"], "country": "EE"}))
    new = pd.concat(new, ignore_index=True)
    # summed per bus and carrier: Germany alone has tens of thousands of small units
    new = new.groupby(["bus", "carrier", "country"], as_index=False).p_nom.sum()
    new["avail"] = new.p_nom
    new["generator_id"] = -10_000_000 - np.arange(len(new))
    gen = pd.concat([gen, new], ignore_index=True)

    rows = []
    ob = read("buses").set_index("bus_id")
    links = read("links")
    for _, l in links[links.under_construction == "f"].iterrows():
        pair = []
        for end in (l.bus0, l.bus1):
            c, x, y = ob.country[end], ob.x[end], ob.y[end]
            if c not in ends:
                break
            i, d = nearest(ends[c], [x], [y])
            if d[0] > LINK_KM:
                break
            pair.append(dict(bus=ends[c].index[i[0]], carrier="DC", country=c, p=0.0, link=l.link_id, rating=l.p_nom))
        if len(pair) == 2:
            z = [(r["country"], bus.area[r["bus"]]) for r in pair]
            if z[0] != z[1]:  # a link within one zone: its flow is not published
                rows += pair
    for c in ends:
        p = plants_of("Germany" if c == "DE" else COUNTRIES[c]["name"])
        p = p[p.Technology == "Pumped Storage"]
        if len(p):
            i, _ = nearest(ends[c], p.lon.values, p.lat.values)
            s = p.Capacity.groupby(ends[c].index.values[i]).sum()
            rows += [dict(bus=b, carrier="pump", country=c, p=0.0, rating=w) for b, w in s.items()]
    rows = pd.DataFrame(rows)
    rows["load_id"] = -20_000_000 - np.arange(len(rows))
    print(f"{(rows.carrier == 'DC').sum() // 2} HVDC links, {(rows.carrier == 'pump').sum()} buses with pumped storage")
    return pd.concat([load.assign(link=None, rating=0.0), rows], ignore_index=True), gen


def fill(need, cap):
    """`need` MW over the machines, pro rata to their capacity `cap` left."""
    total = cap.sum()
    return cap * min(1.0, need / total) if total > 0 else cap * 0.0


def dispatch(snap, load, gen, bus, zones):
    """Set load.p and gen.p from the measurements; return a frame of the zones."""
    load, gen = load.copy(), gen.copy()
    load["zone"], gen["zone"] = zones(load, bus).values, zones(gen, bus).values
    area = pd.Series(load.bus.map(bus.area).values, index=load.zone.values)
    area = area[~area.index.duplicated()]
    names = sorted(set(load.zone) | set(gen.zone))
    bz = bidding_zone(bus)
    load["bz"], gen["bz"] = load.bus.map(bz), gen.bus.map(bz)
    for c in {"SE", "NO", "DK"} & set(load.country):
        mine = (load.country == c) & (load.carrier == "AC")
        now = load.p[mine].groupby(load.bz[mine]).sum()
        to = snap.zone_shares(c).reindex(now.index)  # Denmark's east is not always modelled
        load.loc[mine, "p"] *= load.bz[mine].map(to / (now / now.sum()))

    # --- exchanges: AC by the borders there are, HVDC by the links ---
    of = {}  # (country, area) -> zone
    for z in names:
        of[z.split()[0], area[z]] = z
    ac_borders = {tuple(b.split("-")) for b in bus.border.unique() if b}
    into = pd.Series(0.0, index=names)
    borders = []
    dc = load[load.carrier == "DC"]
    ends = dc.groupby("link").agg(a=("zone", "first"), b=("zone", "last"), rating=("rating", "first"))
    free = []  # links within a country, between its areas
    for link, l in ends.iterrows():
        if l.a.split()[0] == l.b.split()[0] and "NI" not in (source(l.a), source(l.b)):
            free.append((link, l))
    links_of = {}
    for link, l in ends.iterrows():
        key = tuple(sorted([source(l.a), source(l.b)]))
        if key[0] != key[1]:
            links_of.setdefault(key, []).append(link)
    modelled = {source(z) for z in names}
    for (a, b), mw in sorted(snap.flow.items()):
        if a >= b or a not in modelled or b not in modelled:
            continue
        ac, links = (a, b) in ac_borders, links_of.get((a, b), [])
        share = (DC_SHARE.get(f"{a}-{b}", 0.0) if ac else 1.0) if links else 0.0
        on_dc, on_ac = mw * share, mw * (1 - share)
        if not ac and not links:
            if abs(mw) > 1:
                print(f"  {a}-{b}: {mw:.0f} MW measured, but neither line nor link in the case: left out")
            continue
        if ac:
            # the area both lie in (Denmark's west with Germany, its east with Sweden)
            common = [x for x in bus.area.unique() if (a, x) in of and (b, x) in of]
            into[of[a, common[0]]] -= on_ac
            into[of[b, common[0]]] += on_ac
        cap = ends.rating.reindex(links)
        for link in links:
            p = on_dc * cap[link] / cap.sum()
            for i in dc.index[dc.link == link]:
                sign = 1 if source(load.zone[i]) == a else -1
                load.loc[i, "p"] = sign * p
                into[load.zone[i]] -= sign * p
        borders.append((f"{a}-{b}", mw, on_dc, on_ac if ac and share < 1 else np.nan))

    # --- load and pumping ---
    demand, pumping, weight = {}, pd.Series(0.0, index=names), {}
    for z in names:
        s, c = source(z), z.split()[0]
        mine = (load.zone == z) & (load.carrier == "AC")
        whole = (load.country == c) & (load.carrier == "AC")
        weight[z] = load.p[mine].sum() / load.p[whole].sum()
        pump = (load.zone == z) & (load.carrier == "pump")
        if pump.any():
            everywhere = load.rating[(load.country == c) & (load.carrier == "pump")].sum()
            pumping[z] = snap.pumping.get(s, 0.0) * load.rating[pump].sum() / everywhere
            load.loc[pump, "p"] = load.rating[pump] / load.rating[pump].sum() * pumping[z]
        if s in ("GB", "NI"):
            demand[z] = snap.mix[s].sum() + into[z] - pumping[z]  # no load published: what is left
        elif s in snap.load:
            demand[z] = snap.load[s] * weight[z]
        else:
            like = COUNTRIES[c]["like"]
            ratio = snap.load[like] / COUNTRIES[like]["mean_load"]
            demand[z] = COUNTRIES[c]["mean_load"] * ratio * weight[z]
            print(f"  {z}: no load measured: its yearly mean times {ratio:.2f}, as in {like}")
    demand = pd.Series(demand)
    need = demand + pumping - into

    # --- each zone's share of its country's measured mix, by capacity ---
    gen["group"] = gen.carrier.map(GROUP)
    wind = gen.country.eq("GB") & gen.group.isin(["wind onshore", "wind offshore"])
    gen.loc[wind, "group"] = "wind"  # published as one
    caps = gen.groupby(["country", "group", "zone"]).p_nom.sum()
    mix = {}
    for z in names:
        s, c = source(z), z.split()[0]
        m = snap.mix.get(s, pd.Series(dtype=float)).copy()
        if s == "NI" and "wind onshore" in m:
            m = m.rename({"wind onshore": "wind"}).groupby(level=0).sum()
        if s not in ("GB", "NI"):
            for g in m.index:
                if (c, g) in caps.index:
                    m[g] *= caps[c, g].get(z, 0.0) / caps[c, g].sum()
                else:
                    m[g] *= weight[z]
        mix[z] = m

    # Denmark's two areas: eSett's generation in each (it has no types there)
    parts = [z for z in names if z.startswith("DK ")]
    if len(parts) == 2:
        total = sum(mix[z].sum() for z in parts)
        measured = snap.zone_gen.total[["DK1", "DK2"]] / snap.zone_gen.total[["DK1", "DK2"]].sum()
        for z in parts:
            mix[z] *= total * measured["DK1" if "Continental" in z else "DK2"] / mix[z].sum()

    # a link between a country's two areas (Great Belt) evens out their balances
    for link, l in free:
        ma, mb = mix[l.a].sum(), mix[l.b].sum()
        p = np.clip((need[l.b] * ma - need[l.a] * mb) / (ma + mb), -l.rating, l.rating)  # from a to b
        for i in dc.index[dc.link == link]:
            load.loc[i, "p"] = p if load.zone[i] == l.a else -p
        need[l.a] += p
        need[l.b] -= p
        into[l.a] -= p
        into[l.b] += p
        print(f"  {l.a} to {l.b}, HVDC: {p:.0f} MW (from the balances)")

    # a link or pump at rest keeps a trace of load: a converter leaves out a load
    # of 0, and the hours of a day (make_day.py) must share their equipment
    idle = load.carrier.isin(["DC", "pump"]) & (load.p.abs() < IDLE_MW)
    load.loc[idle, "p"] = IDLE_MW

    # --- generation ---
    gen["p"] = 0.0
    rows = []
    for z in names:
        g, m = gen[gen.zone == z], mix[z]
        k = need[z] / m.sum() if m.sum() > 0 else np.nan
        p = pd.Series(0.0, index=g.index)
        for group, mw in (m * k).items() if m.sum() > 0 else []:
            mine = g.group == group
            shares = snap.zone_shares(z, group) if z in ("SE", "NO") else None
            for b, share in shares.items() if shares is not None else [(None, 1.0)]:
                here = mine & (g.bz == b) if b else mine
                p[here] += fill(mw * share, g.p_nom[here])
        moved = need[z] - p.sum()
        # a type the plant list has too little of: hydro for hydro, then any other controllable plant
        for groups in [{"reservoir", "run of river"}] if m.get("reservoir", 0) + m.get("run of river", 0) > 0 else []:
            short = sum(max(0.0, m.get(x, 0.0) * k - g.p_nom[g.group == x].sum()) for x in groups)
            mine = g.group.isin(groups)
            p[mine] += fill(short, (g.p_nom - p)[mine])
        for mine in (~g.group.isin(WEATHER | {"wind"}), g.group.notna()):
            rest = need[z] - p.sum()
            if rest > 1e-6:
                p[mine] += fill(rest, (g.p_nom - p)[mine])
        gen.loc[g.index, "p"] = p
        short = need[z] - p.sum()
        rows.append(dict(zone=z, load=demand[z], pumping=pumping[z], net_import=into[z], generation=p.sum(),
                         measured=m.sum(), factor=k, moved=max(0.0, moved), short=max(0.0, short)))
        mine = (load.zone == z) & (load.carrier == "AC")
        load.loc[mine, "p"] *= demand[z] / load.p[mine].sum()
    table = pd.DataFrame(rows).set_index("zone")
    print("MW; factor: generation needed over generation measured; moved: to other types, for want of capacity")
    print(table.round(2).to_string(float_format=lambda v: f"{v:.2f}" if abs(v) < 10 else f"{v:.0f}"))
    if table.short.sum() > 1:
        print(f"  short of capacity, left to the slack: {table.short[table.short > 1].round().to_dict()}")
    return load, gen, table, pd.DataFrame(borders, columns=["border", "measured", "dc", "ac_measured"]).set_index("border")


def trim_losses(net, bus, table, load, zone_of, run, rounds=3):
    """Measured loads hold the losses: take each zone's, as solved, off its loads."""
    ac = net.load.index[net.load.name.str.startswith("load ")]
    z = net.load.bus[ac].map(zone_of)
    p0, q0 = net.load.p_mw[ac].copy(), net.load.q_mvar[ac].copy()
    for _ in range(rounds):
        loss = (net.res_line.pl_mw.groupby(net.line.from_bus.map(zone_of)).sum()
                .add(net.res_trafo.pl_mw.groupby(net.trafo.hv_bus.map(zone_of)).sum(), fill_value=0.0))
        f = z.map(1 - loss.reindex(table.index).fillna(0.0) / table.load)
        net.load.loc[ac, "p_mw"], net.load.loc[ac, "q_mvar"] = p0 * f, q0 * f
        run()
    slack = net.gen.index[net.gen.slack]
    off = net.res_gen.p_mw[slack] - net.gen.p_mw[slack]
    print(f"losses taken off the loads: {loss.sum():.0f} MW; the slacks add {off.round(1).tolist()} MW")


def compare_borders(net, bus, borders, path):
    """The solved AC flow on each border against the measured one."""
    halves = net.line[net.line.to_bus.map(bus.country) == "X"]
    flow = pd.DataFrame({"border": halves.to_bus.map(bus.border), "side": halves.from_bus.map(bus.country),
                         "p": -net.res_line.p_to_mw[halves.index]})
    first = flow[flow.side == flow.border.str[:2]].groupby("border").p.sum()
    out = borders.assign(ac_solved=first.reindex(borders.index))
    out["difference"] = out.ac_solved - out.ac_measured
    out.round(1).to_csv(path)
    c = out.dropna(subset=["difference"])
    print("flows across borders, MW from the first country to the second:")
    print(out.round(0).to_string())
    print(f"{len(c)} AC borders: mean absolute difference {c.difference.abs().mean():.0f} MW, of a mean flow of "
          f"{c.ac_measured.abs().mean():.0f} MW; correlation {c.ac_solved.corr(c.ac_measured):.2f}; same direction on "
          f"{(np.sign(c.ac_solved) == np.sign(c.ac_measured)).sum()}")
