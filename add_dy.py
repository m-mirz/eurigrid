"""Add a CGMES 3.0 DY profile to a converted case: typical dynamic models for its
rotating machines, after ENTSO-E's Dynamic Study Model of Continental Europe.

ENTSO-E's recipe (the model's handbook) gives each large generator the same
standard models, whose parameters its controller test report lists:

- a round rotor machine (SynchronousMachineTimeConstantReactance), here for every
  machine but wind and solar, with the inertia of its kind of plant;
- a SEXS exciter (ExcSEXS) for each of those;
- a TGOV1 governor (GovSteam0) and a PSS2A stabilizer (PssIEEE2B) for those of at
  least GOVERNOR_MW that hold their bus's voltage (so not run of river), but for
  those at a synchronous area's slack, whose output is whatever the rest leaves
  over and may be beyond the valve's limits.

Which machine gets what follows from the equipment alone, so that the hours of a
day share the file. A governor's base is ratedS times ratedPowerFactor, which this
adds to the EQ.

These are typical values, not those of the plants. Only the droop of Continental Europe's
governors is tuned, to the frequency measured after a plant outage in Spain: see DROOP_CE.

    python add_dy.py out/de_ehv_cgmes
"""
import re
import sys
import uuid
from pathlib import Path

NS = uuid.UUID("6f1c1d2e-8a51-4f0e-9a7e-2d3c1b0a9e11")
CIM = "http://iec.ch/TC57/CIM100#"
CONVERTERS = {"WindGeneratingUnit", "SolarGeneratingUnit"}
GOVERNOR_MW = 250.0

# ENTSO-E SG SPD, "Documentation on controller tests in test grid configurations", 2013
POWER_FACTOR = 0.95  # table 1; build_case.py rates the machines by it
MACHINE = {  # tables 1 and 2, per unit on ratedS, open circuit time constants in s
    "RotatingMachineDynamics.damping": 0,
    "RotatingMachineDynamics.saturationFactor": 0,
    "RotatingMachineDynamics.saturationFactor120": 0,
    "RotatingMachineDynamics.statorLeakageReactance": 0.15,
    "RotatingMachineDynamics.statorResistance": 0,
    "SynchronousMachineDetailed.efdBaseRatio": 1,
    "SynchronousMachineDetailed.saturationFactor120QAxis": 0,
    "SynchronousMachineDetailed.saturationFactorQAxis": 0,
    "SynchronousMachineTimeConstantReactance.ks": 0,
    "SynchronousMachineTimeConstantReactance.tc": 0,
    "SynchronousMachineTimeConstantReactance.tpdo": 5.143,
    "SynchronousMachineTimeConstantReactance.tppdo": 0.042,
    "SynchronousMachineTimeConstantReactance.tppqo": 0.083,
    "SynchronousMachineTimeConstantReactance.tpqo": 2.16,
    "SynchronousMachineTimeConstantReactance.xDirectSubtrans": 0.25,
    "SynchronousMachineTimeConstantReactance.xDirectSync": 2,
    "SynchronousMachineTimeConstantReactance.xDirectTrans": 0.35,
    "SynchronousMachineTimeConstantReactance.xQuadSubtrans": 0.3,
    "SynchronousMachineTimeConstantReactance.xQuadSync": 1.8,
    "SynchronousMachineTimeConstantReactance.xQuadTrans": 0.5,
}
DROOP = 0.05  # table 3
# For Continental Europe. With table 3's, the Europe case settles 6 mHz low after losing 1 GW in
# Spain: all capacity counts as running and responds. Measured in October 2011 were 26 mHz
# (Semerow et al., "Dynamic Study Model for the Interconnected Power System of Continental Europe
# in Different Simulation Tools", 2015), to which ENTSO-E raised its model's droop too. The other
# areas keep table 3's: no measurement of theirs is at hand, and with this one losing 385 MW in
# Ireland takes its frequency down by more than 1 Hz.
DROOP_CE = 0.23
GOVERNOR = {"t1": 0.5, "t2": 3, "t3": 10, "dt": 0,  # table 3
            # table 3 has 0 and 1; the handbook wants no controller to start at a limit, and
            # gives 1.05 for it. The same margin below, for the plants standing at 0 MW.
            "vmin": -0.05, "vmax": 1.05}
EXCITER = {"k": 200, "tatb": 0.3, "tb": 10, "te": 0.05, "emin": 0, "emax": 4,  # table 4
           "efdmin": 0, "efdmax": 4, "kc": 0.08, "tc": 0}  # its PI controller is off
STABILIZER = {  # table 5; a PSS2A is a PSS2B without the third lead-lag (t10, t11)
    "ks1": 10, "ks2": 0.1564, "ks3": 1, "tw1": 2, "tw2": 2, "tw3": 2, "tw4": 0,
    "t1": 0.25, "t2": 0.03, "t3": 0.15, "t4": 0.015, "t6": 0, "t7": 2, "t8": 0.5, "t9": 0.1,
    "t10": 0, "t11": 0, "n": 0, "m": 0, "vstmin": -0.1, "vstmax": 0.1,
    "vsi1min": -2, "vsi1max": 2, "vsi2min": -2, "vsi2max": 2,
}
# Inertia constant H, s on ratedS, by the class of the unit: IEEE Reliability Test System
# 1996, table 15, as gridoxide takes it for machines without data
INERTIA = {"HydroGeneratingUnit": 3.30, "NuclearGeneratingUnit": 4.25}
INERTIA_THERMAL = 2.55


def uid(*parts):
    return str(uuid.uuid5(NS, "/".join(map(str, parts))))


def objects(text, cls, how="ID"):
    """mRID -> body of every `cls` the file defines (or describes: how="about")."""
    start = 'rdf:ID="_' if how == "ID" else 'rdf:about="#_'
    return dict(re.findall(rf'<cim:{cls} {start}([^"]+)">(.*?)</cim:{cls}>', text, re.S))


def value(body, prop):
    m = re.search(rf"<cim:{re.escape(prop)}>([^<]*)<", body)
    return m.group(1) if m else None


def ref(body, prop):
    m = re.search(rf'<cim:{re.escape(prop)} rdf:resource="#_([^"]+)"', body)
    return m.group(1) if m else None


def places(eq, tp, sv):
    """The machines at the angle references of the case's synchronous areas, and those in
    Continental Europe: the area Germany is in."""
    at = {t: ref(b, "Terminal.TopologicalNode") for t, b in objects(tp, "Terminal", "about").items()}
    machines = {k: value(b, "IdentifiedObject.name") for k, b in objects(eq, "SynchronousMachine").items()}
    node = {}
    for t, b in objects(eq, "Terminal").items():
        k = ref(b, "Terminal.ConductingEquipment")
        if k in machines:
            node[k] = at[t]
    german = {node[k] for k, name in machines.items() if name.startswith("DE ")}
    refs, continent = set(), set()
    for body in objects(sv, "TopologicalIsland").values():
        refs.add(ref(body, "TopologicalIsland.AngleRefTopologicalNode"))
        nodes = set(re.findall(r'<cim:TopologicalIsland.TopologicalNodes rdf:resource="#_([^"]+)"', body))
        if nodes & german:
            continent |= nodes
    return {k for k, n in node.items() if n in refs}, {k for k, n in node.items() if n in continent}


def main(cgmes_dir):
    eq_path, = Path(cgmes_dir).glob("*_EQ.xml")
    sibling = lambda profile: eq_path.with_name(eq_path.name.replace("_EQ.xml", f"_{profile}.xml"))
    eq = eq_path.read_text()
    eq_model = re.search(r'<md:FullModel rdf:about="([^"]+)"', eq).group(1)
    slack, continent = places(eq, sibling("TP").read_text(), sibling("SV").read_text())
    units = {}
    for cls in sorted(set(re.findall(r"<cim:(\w+GeneratingUnit) rdf:ID", eq))):
        for k, body in objects(eq, cls).items():
            units[k] = (cls, body)

    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<rdf:RDF xmlns:cim="{CIM}" xmlns:md="http://iec.ch/TC57/61970-552/ModelDescription/1#"'
        ' xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:eu="http://iec.ch/TC57/CIM100-European#">',
        f'  <md:FullModel rdf:about="urn:uuid:{uid("dy", eq_model)}">',
        "    <md:Model.created>1970-01-01T00:00:00Z</md:Model.created>",
        "    <md:Model.scenarioTime>1970-01-01T00:00:00Z</md:Model.scenarioTime>",
        "    <md:Model.description>Typical dynamic models, after ENTSO-E's Dynamic Study Model</md:Model.description>",
        "    <md:Model.modelingAuthoritySet>urn:cimoxide:import:matpower</md:Model.modelingAuthoritySet>",
        "    <md:Model.profile>http://iec.ch/TC57/ns/CIM/Dynamics-EU/1.0</md:Model.profile>",
        "    <md:Model.version>1</md:Model.version>",
        f'    <md:Model.DependentOn rdf:resource="{eq_model}"/>',
        "  </md:FullModel>",
    ]

    def add(cls, mrid, name, values, refs):
        out.append(f'  <cim:{cls} rdf:ID="_{mrid}">')
        out.append(f"    <cim:IdentifiedObject.mRID>{mrid}</cim:IdentifiedObject.mRID>")
        out.append(f"    <cim:IdentifiedObject.name>{name}</cim:IdentifiedObject.name>")
        out.append("    <cim:DynamicsFunctionBlock.enabled>true</cim:DynamicsFunctionBlock.enabled>")
        for prop, v in values.items():
            prop = prop if "." in prop else f"{cls}.{prop}"
            out.append(f"    <cim:{prop}>{v}</cim:{prop}>")
        for prop, target in refs.items():
            prop = prop if "." in prop else f"{cls}.{prop}"
            target = f"{CIM}{target}" if "." in target else f"#_{target}"
            out.append(f'    <cim:{prop} rdf:resource="{target}"/>')
        out.append(f"  </cim:{cls}>")

    rotating, governed, energy = set(), 0, 0.0
    for sm, body in objects(eq, "SynchronousMachine").items():
        cls, unit = units[ref(body, "RotatingMachine.GeneratingUnit")]
        if cls in CONVERTERS:
            continue
        rotating.add(sm)
        name = value(body, "IdentifiedObject.name")  # as the EQ has it, escaped
        rated = float(value(body, "RotatingMachine.ratedS"))
        h = INERTIA.get(cls, INERTIA_THERMAL)
        energy += h * rated
        machine, exciter = uid("machine", sm), uid("exciter", sm)
        add("SynchronousMachineTimeConstantReactance", machine, name,
            {"RotatingMachineDynamics.inertia": h, **MACHINE},
            {"SynchronousMachineDynamics.SynchronousMachine": sm,
             "SynchronousMachineDetailed.ifdBaseType": "IfdBaseKind.ifag",
             "modelType": "SynchronousMachineModelKind.subtransient",
             "rotorType": "RotorKind.roundRotor"})
        add("ExcSEXS", exciter, f"{name} exciter", EXCITER,
            {"ExcitationSystemDynamics.SynchronousMachineDynamics": machine})
        holds = float(value(body, "SynchronousMachine.maxQ")) > float(value(body, "SynchronousMachine.minQ"))
        if not holds or sm in slack or float(value(unit, "GeneratingUnit.maxOperatingP")) < GOVERNOR_MW:
            continue
        governed += 1
        add("GovSteam0", uid("governor", sm), f"{name} governor",
            {"mwbase": f"{rated * POWER_FACTOR:.6f}", "r": DROOP_CE if sm in continent else DROOP,
             **GOVERNOR},
            {"TurbineGovernorDynamics.SynchronousMachineDynamics": machine})
        add("PssIEEE2B", uid("stabilizer", sm), f"{name} stabilizer", STABILIZER,
            {"PowerSystemStabilizerDynamics.ExcitationSystemDynamics": exciter,
             "inputSignal1Type": "InputSignalKind.rotorAngularFrequencyDeviation",
             "inputSignal2Type": "InputSignalKind.generatorElectricalPower"})
    out.append("</rdf:RDF>\n")
    sibling("DY").write_text("\n".join(out))

    def rate(m):
        if m.group(2) not in rotating or "RotatingMachine.ratedPowerFactor" in m.group(3):
            return m.group(0)
        return (f"{m.group(1)}\n    <cim:RotatingMachine.ratedPowerFactor>{POWER_FACTOR}"
                f"</cim:RotatingMachine.ratedPowerFactor>{m.group(3)}")

    eq_path.write_text(re.sub(
        r'(<cim:SynchronousMachine rdf:ID="_([^"]+)">)(.*?</cim:SynchronousMachine>)', rate, eq, flags=re.S))
    print(f"{sibling('DY')}: {len(rotating)} machines with exciters, {governed} of them with governor and"
          f" stabilizer; {energy / 1000:.0f} GWs of kinetic energy")


if __name__ == "__main__":
    main(*sys.argv[1:])
