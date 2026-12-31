"""Split a merged eurigrid CGMES case into one IGM per country and a boundary
set, as the TSOs of ENTSO-E exchange their grid models:

    out/<name>_igm/common/<name>_common_EQ.xml        base voltages, regions, limit types
    out/<name>_igm/boundary/<name>_BD_<A>-<B>_EQ.xml  one per border: its boundary points
    out/<name>_igm/<CC>/<name>_<CC>_{EQ,SSH,TP,SV,GL,DY}.xml

build_case.py cut every line between two countries at an X-node in its middle.
Here each X-node's ConnectivityNode moves to its border's boundary file, with a
BoundaryPoint; the substation cimox built around it (busbar, breakers) goes, and
the two half-lines meet on the node itself. Each IGM gets, at each of its
X-nodes, an EquivalentInjection drawing what flowed on into the neighbour, a
TopologicalNode and voltage for the node, a ControlArea whose TieFlows are its
half-lines' boundary ends, and an angle reference of its own in each part of it
that its own lines hold together: alone, it solves to the merged case's state;
merged, the EquivalentInjections on each boundary node cancel.

    python split_igms.py out/de_nb_cgmes out/de_nb_buses.csv out/de_nb_meta.json
"""
import sys
import uuid
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

import pandas as pd

NS = {
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "cim": "http://iec.ch/TC57/CIM100#",
    "eu": "http://iec.ch/TC57/CIM100-European#",
    "md": "http://iec.ch/TC57/61970-552/ModelDescription/1#",
}
for p, u in NS.items():
    ET.register_namespace(p, u)
RDF, CIM, EU, MD = (f"{{{NS[p]}}}" for p in ("rdf", "cim", "eu", "md"))
ID, ABOUT, RES = RDF + "ID", RDF + "about", RDF + "resource"

PROFILE = {
    "EQ": "http://iec.ch/TC57/ns/CIM/CoreEquipment-EU/3.0",
    "EQ_OP": "http://iec.ch/TC57/ns/CIM/Operation-EU/3.0",
    "EQBD": "http://iec.ch/TC57/ns/CIM/EquipmentBoundary-EU/3.0",
    "SSH": "http://iec.ch/TC57/ns/CIM/SteadyStateHypothesis-EU/3.0",
    "TP": "http://iec.ch/TC57/ns/CIM/Topology-EU/3.0",
    "SV": "http://iec.ch/TC57/ns/CIM/StateVariables-EU/3.0",
    "GL": "http://iec.ch/TC57/ns/CIM/GeographicalLocation-EU/3.0",
    "DY": "http://iec.ch/TC57/ns/CIM/Dynamics-EU/1.0",
}
COMMON = "common"
# the property naming the object each kind of object belongs to, so its country
OWNER = [
    "Substation.Region", "Line.Region", "VoltageLevel.Substation", "Equipment.EquipmentContainer",
    "ConnectivityNode.ConnectivityNodeContainer", "TopologicalNode.ConnectivityNodeContainer",
    "Terminal.ConductingEquipment", "OperationalLimitSet.Terminal", "OperationalLimitSet.Equipment",
    "OperationalLimit.OperationalLimitSet", "PowerTransformerEnd.PowerTransformer",
    "RegulatingControl.Terminal", "SvPowerFlow.Terminal", "SvStatus.ConductingEquipment",
    "SvSwitch.Switch", "SvVoltage.TopologicalNode", "SvTapStep.TapChanger",
    "Location.PowerSystemResources", "PositionPoint.Location",
    "SynchronousMachineDynamics.SynchronousMachine", "ExcitationSystemDynamics.SynchronousMachineDynamics",
    "TurbineGovernorDynamics.SynchronousMachineDynamics", "PowerSystemStabilizerDynamics.ExcitationSystemDynamics",
]
SHARED = {"BaseVoltage", "GeographicalRegion", "OperationalLimitType"}
BRANCHES = {"ACLineSegment", "PowerTransformer", "SeriesCompensator"}


def local(tag):
    return tag.split("}", 1)[1]


def key(el):
    """The mRID an element defines or describes."""
    v = el.get(ID) or el.get(ABOUT)
    return v.lstrip("#").lstrip("_")


def ref(el, prop):
    for c in el:
        if local(c.tag) == prop and c.get(RES):
            return c.get(RES).lstrip("#").lstrip("_")
    return None


def text(el, prop):
    for c in el:
        if local(c.tag) == prop:
            return c.text
    return None


def set_ref(el, prop, target):
    for c in el:
        if local(c.tag) == prop:
            c.set(RES, f"#_{target}")
            return
    raise KeyError(prop)


def new_id(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "urn:eurigrid:" + "/".join(map(str, parts))))


def obj(cls, mrid, about=False, ns=CIM):
    el = ET.Element(ns + cls)
    el.set(ABOUT if about else ID, f"#_{mrid}" if about else f"_{mrid}")
    if not about:
        sub(el, "IdentifiedObject.mRID", mrid)
    return el


def sub(el, prop, value=None, res=None, ns=CIM):
    c = ET.SubElement(el, ns + prop)
    if res is not None:
        c.set(RES, res if res.startswith("http") else f"#_{res}")
    else:
        c.text = str(value).lower() if isinstance(value, bool) else str(value)
    return c


class Case:
    def __init__(self, cgmes_dir):
        self.files = {}
        for f in sorted(Path(cgmes_dir).glob("*.xml")):
            prof = f.stem.rsplit("_", 1)[1]
            self.files[prof] = [el for el in ET.parse(f).getroot() if local(el.tag) != "FullModel"]
        self.eq = {key(el): el for el in self.files["EQ"]}
        self.tp_def = {key(el): el for el in self.files["TP"] if el.get(ID)}
        self.tn_of = {key(el): ref(el, n) for el in self.files["TP"]
                      for n in ("ConnectivityNode.TopologicalNode", "Terminal.TopologicalNode")
                      if el.get(ABOUT) and ref(el, n)}
        self.by_cls = defaultdict(list)
        for k, el in self.eq.items():
            self.by_cls[local(el.tag)].append(k)
        self.terminals = defaultdict(list)
        for t in self.by_cls["Terminal"]:
            self.terminals[ref(self.eq[t], "Terminal.ConductingEquipment")].append(t)
        self.ssh = {key(el): el for el in self.files["SSH"]}
        self.flow = {ref(el, "SvPowerFlow.Terminal"): el for el in self.files["SV"]
                     if local(el.tag) == "SvPowerFlow"}
        self.voltage_ = {ref(el, "SvVoltage.TopologicalNode"): el for el in self.files["SV"]
                        if local(el.tag) == "SvVoltage"}
        self.voltage = self.voltage_

    def phasor(self, tn):
        import cmath, math
        v = self.voltage[tn]
        return cmath.rect(float(text(v, "SvVoltage.v")), math.radians(float(text(v, "SvVoltage.angle"))))

    def line_flow(self, line, terminal):
        """MW and Mvar into an ACLineSegment at `terminal`, from the solved voltages (the SV
        holds no branch flows): its pi model, voltages line to line in kV."""
        el = self.eq[line]
        z = complex(float(text(el, "ACLineSegment.r")), float(text(el, "ACLineSegment.x")))
        y = complex(float(text(el, "ACLineSegment.gch") or 0), float(text(el, "ACLineSegment.bch") or 0))
        far = [t for t in self.terminals[line] if t != terminal][0]
        v1, v2 = self.phasor(self.tn_of[terminal]), self.phasor(self.tn_of[far])
        s = v1 * ((v1 - v2) / z + v1 * y / 2).conjugate()
        return s.real, s.imag


def main(cgmes_dir, buses_csv, meta_json):
    import json
    name = Path(cgmes_dir).name.removesuffix("_cgmes")
    out = Path(cgmes_dir).parent / f"{name}_igm"
    areas = json.loads(Path(meta_json).read_text())["areas"]
    buses = pd.read_csv(buses_csv, index_col=0, keep_default_na=False)
    case = Case(cgmes_dir)
    eq = case.eq

    # --- whose each object is ---
    owner = {}
    for el in [*case.files["EQ"], *case.tp_def.values(), *case.files["SV"], *case.files["GL"], *case.files["DY"]]:
        for p in OWNER:
            if (r := ref(el, p)) is not None:
                owner[key(el)] = r
                break
    country = {}
    for k in case.by_cls["SubGeographicalRegion"]:
        country[k] = areas[text(eq[k], "IdentifiedObject.name").split()[-1]]
    for cls in SHARED:
        for k in case.by_cls[cls]:
            country[k] = COMMON

    def whose(k):
        path = []
        while k not in country:
            path.append(k)
            k = owner.get(k)
            if k is None:
                for p in path:
                    country[p] = None
                return None
        for p in path:
            country[p] = country[k]
        return country[k]

    # --- the X-nodes ---
    xbus = buses[buses.country == "X"]
    bus_cn = {}  # MATPOWER bus -> its node
    for k in case.by_cls["ConnectivityNode"]:
        d = text(eq[k], "IdentifiedObject.description") or ""
        if d.startswith("MATPOWER bus "):
            bus_cn[int(d.split()[-1])] = k
    xnodes = {}  # X node's CN -> facts
    for b, row in xbus.iterrows():
        cn = bus_cn[b]
        xnodes[cn] = dict(bus=b, border=row.border, tn=case.tn_of[cn], kv=row.v_nom, halves={},
                          name=text(eq[cn], "IdentifiedObject.name"))
    x_tn = {f["tn"]: cn for cn, f in xnodes.items()}
    # every terminal of the X substations: a half-line's lands on the X node, the rest go
    moved, dropped = {}, set()
    for t in case.by_cls["Terminal"]:
        cn = ref(eq[t], "Terminal.ConnectivityNode")
        if whose(cn) != "X":
            continue
        ce = ref(eq[t], "Terminal.ConductingEquipment")
        if local(eq[ce].tag) == "ACLineSegment":
            xcn = x_tn[case.tn_of[cn]]
            moved[t] = xcn
            xnodes[xcn]["halves"][whose(ce)] = (ce, t)
        else:
            dropped.add(t)
    for cn, f in xnodes.items():
        assert len(f["halves"]) == 2, (f["name"], f["halves"])
    for k in list(eq):
        if whose(k) == "X" and k not in xnodes:
            dropped.add(k)
    for k in list(country):
        if country[k] == "X" and k not in xnodes:
            dropped.add(k)

    codes = sorted({c for c in areas.values() if c != "X"})
    print(f"{len(codes)} IGMs, {len(xnodes)} boundary points on "
          f"{len({f['border'] for f in xnodes.values()})} borders")

    # --- sort every element into its output file ---
    files = defaultdict(list)  # (folder, profile) -> elements
    unowned = defaultdict(int)

    def place(prof, el, k):
        if k in dropped:
            return
        c = COMMON if k in xnodes and prof == "EQ" else whose(k)
        if c is None:
            unowned[local(el.tag)] += 1
            return
        if c == "X":
            # an X node's TN: both IGMs' TP hold it, as their SV its voltage
            return
        if c == COMMON and prof != "EQ":
            if prof == "GL":  # the coordinate system: each IGM its own
                return
            unowned[local(el.tag)] += 1
            return
        if k in moved and prof == "EQ":
            set_ref(el, "Terminal.ConnectivityNode", moved[k])
        files[(c, prof)].append(el)

    for prof in ("EQ", "SSH", "TP", "GL", "DY"):
        for el in case.files[prof]:
            if local(el.tag) == "CoordinateSystem":
                continue
            place(prof, el, key(el))
    for el in case.files["SV"]:
        if local(el.tag) != "TopologicalIsland":
            place("SV", el, key(el))
    # the X nodes' CNs leave the common pile for their borders' boundary files
    boundary = defaultdict(list)
    files[(COMMON, "EQ")] = [el for el in files[(COMMON, "EQ")] if key(el) not in xnodes]
    if unowned:
        print(f"left out, owner unknown: {dict(unowned)}")

    region = case.by_cls["GeographicalRegion"][0]
    bd_region = new_id(name, "boundary region")
    sgr = obj("SubGeographicalRegion", bd_region)
    sub(sgr, "IdentifiedObject.name", "Boundary")
    sub(sgr, "SubGeographicalRegion.Region", res=region)
    files[(COMMON, "EQ")].append(sgr)
    for k in case.by_cls["SubGeographicalRegion"]:
        c = country[k]
        if c == "X":
            continue
        el = eq[k]
        for e in el:
            if local(e.tag) == "IdentifiedObject.name":
                e.text = c
    bv_of = {}
    for k in case.by_cls["BaseVoltage"]:
        bv_of[float(text(eq[k], "BaseVoltage.nominalVoltage"))] = k

    # --- boundary points ---
    station = {}
    for k in case.by_cls["Substation"]:
        station[k] = text(eq[k], "IdentifiedObject.name")

    def substation_of(cn):
        vl = ref(eq[cn], "ConnectivityNode.ConnectivityNodeContainer")
        return station.get(ref(eq[vl], "VoltageLevel.Substation"), "")

    # where each substation is (GL), for the half-lines' routes to their X nodes
    point_of = {}
    for el in case.files["GL"]:
        if local(el.tag) == "PositionPoint":
            point_of[ref(el, "PositionPoint.Location")] = (text(el, "PositionPoint.xPosition"),
                                                          text(el, "PositionPoint.yPosition"))
    located = {}
    for el in case.files["GL"]:
        if local(el.tag) == "Location" and key(el) in point_of:
            located[ref(el, "Location.PowerSystemResources")] = point_of[key(el)]

    containers = {}
    for cn, f in xnodes.items():
        a, b = f["border"].split("-")
        line = new_id(name, "boundary line", cn)
        containers[cn] = line
        short = f"X {f['border']} {f['bus']}"
        el = obj("Line", line)
        sub(el, "IdentifiedObject.name", short)
        sub(el, "Line.Region", res=bd_region)
        node = eq[cn]
        set_ref(node, "ConnectivityNode.ConnectivityNodeContainer", line)
        far = {}
        for c, (ce, t) in f["halves"].items():
            other = [x for x in case.terminals[ce] if x != t][0]
            far[c] = substation_of(ref(eq[other], "Terminal.ConnectivityNode"))
        bp = obj("BoundaryPoint", new_id(name, "boundary point", cn), ns=EU)
        sub(bp, "IdentifiedObject.name", f"{far[a]} - {far[b]} {int(f['kv'])} kV")
        sub(bp, "IdentifiedObject.description", f"Boundary point {short}, {int(f['kv'])} kV")
        sub(bp, "BoundaryPoint.ConnectivityNode", res=cn, ns=EU)
        sub(bp, "BoundaryPoint.fromEndIsoCode", a, ns=EU)
        sub(bp, "BoundaryPoint.fromEndName", far[a], ns=EU)
        sub(bp, "BoundaryPoint.fromEndNameTso", f"TSO {a}", ns=EU)
        sub(bp, "BoundaryPoint.toEndIsoCode", b, ns=EU)
        sub(bp, "BoundaryPoint.toEndName", far[b], ns=EU)
        sub(bp, "BoundaryPoint.toEndNameTso", f"TSO {b}", ns=EU)
        sub(bp, "BoundaryPoint.isDirectCurrent", False, ns=EU)
        sub(bp, "BoundaryPoint.isExcludedFromAreaInterchange", False, ns=EU)
        boundary[f["border"]] += [node, el, bp]

    # --- per IGM: the X nodes' TN and voltage, equivalent injections, control area ---
    injections = {}  # (country, X node's TN) -> (EQ element, SSH element, kV, MW)
    tie = defaultdict(list)  # country -> [(xcn, own half, own terminal, other half's terminal)]
    for cn, f in xnodes.items():
        (c0, (l0, t0)), (c1, (l1, t1)) = f["halves"].items()
        tie[c0].append((cn, l0, t0, t1))
        tie[c1].append((cn, l1, t1, t0))
    for c in codes:
        add = lambda prof, el: files[(c, prof)].append(el)
        area = new_id(name, c, "control area")
        load_area = obj("LoadArea", new_id(name, c, "load area"))
        sub(load_area, "IdentifiedObject.name", c)
        add("EQ", load_area)
        ca = obj("ControlArea", area)
        sub(ca, "IdentifiedObject.name", c)
        sub(ca, "ControlArea.EnergyArea", res=key(load_area))
        sub(ca, "ControlArea.type", res=NS["cim"] + "ControlAreaTypeKind.Interchange")
        add("EQ", ca)
        export = 0.0
        for cn, line, own_t, other_t in tie[c]:
            f = xnodes[cn]
            tn = f["tn"]
            # TP: the X node's TN, in the boundary's container
            node = ET.fromstring(ET.tostring(case.tp_def[tn]))
            set_ref(node, "TopologicalNode.ConnectivityNodeContainer", containers[cn])
            add("TP", node)
            cnel = obj("ConnectivityNode", cn, about=True)
            sub(cnel, "ConnectivityNode.TopologicalNode", res=tn)
            add("TP", cnel)
            v = case.voltage[tn]
            sv = ET.Element(CIM + "SvVoltage")
            sv.set(ID, f"_{new_id(name, c, 'sv voltage', tn)}")
            sub(sv, "SvVoltage.TopologicalNode", res=tn)
            sub(sv, "SvVoltage.angle", text(v, "SvVoltage.angle"))
            sub(sv, "SvVoltage.v", text(v, "SvVoltage.v"))
            add("SV", sv)
            # the neighbour beyond, as an injection drawing what flowed on into it
            other_line = xnodes[cn]["halves"][[k for k in f["halves"] if k != c][0]][0]
            p, q = case.line_flow(other_line, other_t)
            export += p
            ei_id = new_id(name, c, "equivalent injection", cn)
            t_id = new_id(name, c, "equivalent injection terminal", cn)
            ei = obj("EquivalentInjection", ei_id)
            sub(ei, "IdentifiedObject.name", f"{f['name']} {f['border']}")
            sub(ei, "IdentifiedObject.description", "The grid beyond the boundary point")
            sub(ei, "ConductingEquipment.BaseVoltage", res=bv_of[float(f["kv"])])
            sub(ei, "Equipment.EquipmentContainer", res=ref(eq[line], "Equipment.EquipmentContainer"))
            sub(ei, "EquivalentInjection.regulationCapability", False)
            add("EQ", ei)
            t = obj("Terminal", t_id)
            sub(t, "IdentifiedObject.name", f"{f['name']} {f['border']} T1")
            sub(t, "ACDCTerminal.sequenceNumber", 1)
            sub(t, "Terminal.ConductingEquipment", res=ei_id)
            sub(t, "Terminal.ConnectivityNode", res=cn)
            sub(t, "Terminal.phases", res=NS["cim"] + "PhaseCode.ABC")
            add("EQ", t)
            s = obj("EquivalentInjection", ei_id, about=True)
            sub(s, "Equipment.inService", True)
            sub(s, "EquivalentInjection.p", f"{p:.4f}")
            sub(s, "EquivalentInjection.q", f"{q:.4f}")
            sub(s, "EquivalentInjection.regulationStatus", False)
            add("SSH", s)
            injections[(c, tn)] = (ei, s, float(text(v, "SvVoltage.v")), p)
            s = obj("Terminal", t_id, about=True)
            sub(s, "ACDCTerminal.connected", True)
            add("SSH", s)
            s = obj("Terminal", t_id, about=True)
            sub(s, "Terminal.TopologicalNode", res=tn)
            add("TP", s)
            for cls, props in (("SvPowerFlow", [("SvPowerFlow.Terminal", t_id), ("SvPowerFlow.p", f"{p:.4f}"),
                                                ("SvPowerFlow.q", f"{q:.4f}")]),
                               ("SvStatus", [("SvStatus.ConductingEquipment", ei_id), ("SvStatus.inService", True)])):
                s = ET.Element(CIM + cls)
                s.set(ID, f"_{new_id(name, c, cls, cn)}")
                for prop, val in props:
                    if prop.endswith((".Terminal", ".ConductingEquipment")):
                        sub(s, prop, res=val)
                    else:
                        sub(s, prop, val)
                add("SV", s)
            # GL: the half-line's route, from its substation to the X node, which places the node
            far_t = [t for t in case.terminals[line] if t != own_t][0]
            vl = ref(eq[ref(eq[far_t], "Terminal.ConnectivityNode")], "ConnectivityNode.ConnectivityNodeContainer")
            start = located.get(ref(eq[vl], "VoltageLevel.Substation"))
            if start is not None:
                loc = obj("Location", new_id(name, c, "route", cn))
                sub(loc, "IdentifiedObject.name", text(eq[line], "IdentifiedObject.name"))
                sub(loc, "Location.CoordinateSystem", res=new_id(name, c, "coordinate system"))
                sub(loc, "Location.PowerSystemResources", res=line)
                add("GL", loc)
                xb = buses.loc[f["bus"]]
                for i, (x, y) in enumerate([start, (f"{xb.x:.6f}", f"{xb.y:.6f}")], 1):
                    pt = ET.Element(CIM + "PositionPoint")
                    pt.set(ID, f"_{new_id(name, c, 'route point', cn, i)}")
                    sub(pt, "PositionPoint.Location", res=key(loc))
                    sub(pt, "PositionPoint.sequenceNumber", i)
                    sub(pt, "PositionPoint.xPosition", x)
                    sub(pt, "PositionPoint.yPosition", y)
                    add("GL", pt)
            tf = obj("TieFlow", new_id(name, c, "tie flow", cn))
            sub(tf, "IdentifiedObject.name", f"{f['name']} {f['border']}")
            sub(tf, "TieFlow.ControlArea", res=area)
            sub(tf, "TieFlow.Terminal", res=own_t)
            sub(tf, "TieFlow.positiveFlowIn", True)
            add("EQ", tf)
        s = obj("ControlArea", area, about=True)
        # CGMES counts what flows into the area.
        sub(s, "ControlArea.netInterchange", f"{0.0 - export:.4f}")
        sub(s, "ControlArea.pTolerance", 10)
        add("SSH", s)

    references(case, codes, files, xnodes, name, whose, injections)
    write(out, name, codes, files, boundary, xnodes)


def references(case, codes, files, xnodes, name, whose, injections):
    """Each IGM's angle references: the merged case's own where it lies in the
    IGM, else the largest voltage-holding machine of each part the IGM's own
    branches hold together; and its topological islands. A part without such a
    machine (Luxembourg, a node between two borders) takes the boundary node
    behind its half-line of the least impedance, its equivalent injection
    holding the voltage there: the same one whatever the hour, as that the
    injection can hold it is in the EQ, which the hours of a day share."""
    eq = case.eq
    tn_country = {}
    for k, el in case.tp_def.items():
        if local(el.tag) == "TopologicalNode":
            tn_country[k] = whose(k)
    x_tn = {f["tn"] for f in xnodes.values()}
    parent = {}

    def find(a):
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for cls in BRANCHES:
        for br in case.by_cls[cls]:
            tns = [case.tn_of.get(t) for t in case.terminals[br]]
            tns = [t for t in tns if t]
            if any(t in x_tn for t in tns):
                continue  # through an X node: two IGMs, not one part
            for t in tns[1:]:
                parent[find(tns[0])] = find(t)
    old_ref = {}
    for el in case.files["SV"]:
        if local(el.tag) == "TopologicalIsland":
            old_ref[ref(el, "TopologicalIsland.AngleRefTopologicalNode")] = True
    machines = defaultdict(list)  # part -> [(ratedS, machine, tn)]
    for m in case.by_cls["SynchronousMachine"]:
        s = case.ssh.get(m)
        if s is None or text(s, "RegulatingCondEq.controlEnabled") != "true":
            continue
        # cimox has every machine at such a bus regulate, wind and solar too: not a reference
        if float(text(eq[m], "SynchronousMachine.maxQ") or 0) <= float(text(eq[m], "SynchronousMachine.minQ") or 0):
            continue
        tn = case.tn_of.get(case.terminals[m][0])
        machines[find(tn)].append((float(text(eq[m], "RotatingMachine.ratedS") or 0), m, tn))
    x_at = {f["tn"]: f for f in xnodes.values()}

    def impedance(c, tn):
        half = eq[x_at[tn]["halves"][c][0]]
        return abs(complex(float(text(half, "ACLineSegment.r")), float(text(half, "ACLineSegment.x"))))

    for c in codes:
        parts = defaultdict(list)
        for tn, cc in tn_country.items():
            if cc == c:
                parts[find(tn)].append(tn)
        for f in xnodes.values():
            if c in f["halves"]:
                # the X node joins the part its own half-line comes from
                line = f["halves"][c][0]
                other = [case.tn_of[t] for t in case.terminals[line] if case.tn_of[t] != f["tn"]][0]
                parts[find(other)].append(f["tn"])
        k = 0
        for root, tns in sorted(parts.items(), key=lambda kv: -len(kv[1])):
            own = [t for t in tns if t not in x_tn]
            if not own:
                continue
            mine = set(own)
            angle = next((t for t in own if t in old_ref), None)
            if angle is None:
                cand = [m for m in machines.get(root, []) if m[2] in mine]
                xs = [t for t in tns if t in x_tn]
                if cand:
                    _, m, angle = max(cand)
                    for e in case.ssh[m]:
                        if local(e.tag) == "SynchronousMachine.referencePriority":
                            e.text = "1"
                elif xs:
                    angle = min(xs, key=lambda t: (impedance(c, t), t))
                    ei, ssh, kv, _ = injections[(c, angle)]
                    for e in ei:
                        if local(e.tag) == "EquivalentInjection.regulationCapability":
                            e.text = "true"
                    for e in ssh:
                        if local(e.tag) == "EquivalentInjection.regulationStatus":
                            e.text = "true"
                    sub(ssh, "EquivalentInjection.regulationTarget", f"{kv:.4f}")
                    print(f"  {c}: a part of {len(own)} nodes without a machine holding voltage: "
                          f"its nearest boundary node takes the angle reference")
                else:
                    print(f"  {c}: a part of {len(own)} nodes without machine or boundary: no angle reference")
                    continue
            k += 1
            isl = obj("TopologicalIsland", new_id(name, c, "island", k))
            sub(isl, "IdentifiedObject.name", f"{c} {k}")
            sub(isl, "TopologicalIsland.AngleRefTopologicalNode", res=angle)
            for t in tns:
                sub(isl, "TopologicalIsland.TopologicalNodes", res=t)
            files[(c, "SV")].append(isl)
        if k > 1:
            print(f"  {c}: {k} parts held together by its own branches")


def header(mrid, profiles, authority, description, depends):
    fm = ET.Element(MD + "FullModel")
    fm.set(ABOUT, f"urn:uuid:{mrid}")
    for d in depends:
        ET.SubElement(fm, MD + "Model.DependentOn").set(RES, f"urn:uuid:{d}")
    for prop, val in (("Model.created", "1970-01-01T00:00:00Z"), ("Model.description", description),
                      ("Model.modelingAuthoritySet", authority),
                      ("Model.scenarioTime", "1970-01-01T00:00:00Z"), ("Model.version", "1")):
        ET.SubElement(fm, MD + prop).text = val
    for p in profiles.split("+"):
        ET.SubElement(fm, MD + "Model.profile").text = PROFILE[p]
    return fm


def save(path, fm, elements):
    root = ET.Element(RDF + "RDF")
    root.append(fm)
    root.extend(sorted(elements, key=lambda e: (local(e.tag), key(e) if (e.get(ID) or e.get(ABOUT)) else "")))
    ET.indent(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(path, encoding="UTF-8", xml_declaration=True)


def write(out, name, codes, files, boundary, xnodes):
    import shutil
    shutil.rmtree(out, ignore_errors=True)
    model = lambda *p: new_id(name, "model", *p)
    common = model(COMMON, "EQ")
    save(out / COMMON / f"{name}_common_EQ.xml",
         header(common, "EQ", "urn:eurigrid:common", f"{name}: base voltages, regions and limit types", []),
         files[(COMMON, "EQ")])
    for border, els in sorted(boundary.items()):
        save(out / "boundary" / f"{name}_BD_{border}_EQ.xml",
             header(model("BD", border), "EQBD", "urn:eurigrid:boundary",
                    f"{name}: boundary points on the border {border}", [common]), els)
    for c in codes:
        borders = sorted({f["border"] for f in xnodes.values() if c in f["halves"]})
        auth = f"urn:eurigrid:{c}"
        eq_dep = [common] + [model("BD", b) for b in borders]
        desc = f"{name}: the grid of {c}"
        ids = {p: model(c, p) for p in ("EQ", "SSH", "TP", "SV", "GL", "DY")}
        deps = {"EQ": eq_dep, "SSH": [ids["EQ"]], "TP": [ids["SSH"]], "SV": [ids["TP"], ids["SSH"]],
                "GL": [ids["EQ"]], "DY": [ids["EQ"]]}
        for p in ids:
            els = files[(c, p)]
            if p == "DY" and not els:  # no rotating machine (Luxembourg)
                continue
            if p == "GL":
                cs = new_id(name, c, "coordinate system")
                el = obj("CoordinateSystem", cs)
                sub(el, "IdentifiedObject.name", "WGS84")
                sub(el, "CoordinateSystem.crsUrn", "urn:ogc:def:crs:EPSG::4326")
                for loc in els:
                    if local(loc.tag) == "Location":
                        set_ref(loc, "Location.CoordinateSystem", cs)
                els = els + [el]
            save(out / c / f"{name}_{c}_{p}.xml", header(ids[p], "EQ+EQ_OP" if p == "EQ" else p, auth, desc, deps[p]), els)
    n = sum(1 for _ in out.rglob("*.xml"))
    print(f"wrote {n} files to {out}")


if __name__ == "__main__":
    main(*sys.argv[1:4])
