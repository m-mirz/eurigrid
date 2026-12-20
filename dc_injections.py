"""Have the load of every bus with an HVDC end be an EquivalentInjection:

    .venv/bin/python dc_injections.py out/<name>_cgmes out/<name>_meta.json

CGMES has no negative loads, so cimox writes a bus's load as an
EquivalentInjection where an HVDC link brings in more than the bus draws, else
as an EnergyConsumer, under the same id. The class would follow the direction
of the link, and the hours of a day (make_day.py) must share their equipment.
Without "dc_buses" in the meta file (no --snapshot) nothing changes.
"""
import json
import re
import sys
from pathlib import Path


def main(folder, meta):
    buses = set(json.loads(Path(meta).read_text()).get("dc_buses", []))
    if not buses:
        return
    eq, ssh = (next(Path(folder).glob(f"*_{p}.xml")) for p in ("EQ", "SSH"))
    changed, found = set(), set()

    def equipment(m):
        bus = int(re.search(r"<cim:IdentifiedObject.name>\S+ (\d+) \S+ load<", m[0])[1])
        if bus not in buses:
            return m[0]
        found.add(bus)
        if m[1] == "EquivalentInjection":
            return m[0]
        changed.add(m[2])
        text = m[0].replace("cim:EnergyConsumer", "cim:EquivalentInjection")
        return re.sub(r"(\n\s*)(<cim:IdentifiedObject.mRID>)",
                      r"\1<cim:EquivalentInjection.regulationCapability>false"
                      r"</cim:EquivalentInjection.regulationCapability>\1\2", text, count=1)

    def state(m):
        if m[1] not in changed:
            return m[0]
        text = m[0].replace("cim:EnergyConsumer", "cim:EquivalentInjection")
        return re.sub(r"(\n\s*)(</cim:EquivalentInjection>)$",
                      r"\1  <cim:EquivalentInjection.regulationStatus>false"
                      r"</cim:EquivalentInjection.regulationStatus>\1\2", text)

    eq.write_text(re.sub(r'<cim:(EnergyConsumer|EquivalentInjection) rdf:ID="_([^"]+)">.*?</cim:\1>',
                         equipment, eq.read_text(), flags=re.S))
    ssh.write_text(re.sub(r'<cim:EnergyConsumer rdf:about="#_([^"]+)">.*?</cim:EnergyConsumer>',
                          state, ssh.read_text(), flags=re.S))
    if found != buses:
        raise SystemExit(f"no load in {eq} at the HVDC buses {sorted(buses - found)}")
    print(f"{len(buses)} buses with an HVDC end: their loads are EquivalentInjections ({len(changed)} were not)")


if __name__ == "__main__":
    main(*sys.argv[1:])
