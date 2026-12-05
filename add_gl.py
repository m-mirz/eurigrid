"""Add a CGMES 3.0 GL profile to a converted case: one WGS84 point per substation.

The MATPOWER importer names each substation after one of its buses, without
the trailing voltage: "DE 30931" for bus "DE 30931 380". The number is the eGon
bus id, whose coordinates are in out/<name>_buses.csv.

    python add_gl.py out/de_hv_cgmes/de_hv_EQ.xml out/de_hv_buses.csv
"""
import re
import sys
import uuid
from pathlib import Path
from xml.sax.saxutils import escape

import pandas as pd

NS = uuid.UUID("6f1c1d2e-8a51-4f0e-9a7e-2d3c1b0a9e11")


def uid(*parts):
    return str(uuid.uuid5(NS, "/".join(map(str, parts))))


def main(eq_path, buses_csv):
    eq_path = Path(eq_path)
    eq = eq_path.read_text()
    buses = pd.read_csv(buses_csv, index_col=0)
    eq_model = re.search(r'<md:FullModel rdf:about="([^"]+)"', eq).group(1)
    subs = re.findall(
        r'<cim:Substation rdf:ID="_([^"]+)">.*?<cim:IdentifiedObject.name>([^<]*)</cim:IdentifiedObject.name>',
        eq, re.S,
    )
    cs = uid("crs")
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rdf:RDF xmlns:cim="http://iec.ch/TC57/CIM100#" xmlns:md="http://iec.ch/TC57/61970-552/ModelDescription/1#"'
        ' xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:eu="http://iec.ch/TC57/CIM100-European#">',
        f'  <md:FullModel rdf:about="urn:uuid:{uid("gl", eq_model)}">',
        "    <md:Model.created>1970-01-01T00:00:00Z</md:Model.created>",
        "    <md:Model.scenarioTime>1970-01-01T00:00:00Z</md:Model.scenarioTime>",
        "    <md:Model.description>Substation locations from the eGon2035 grid (OpenStreetMap, ODbL)</md:Model.description>",
        "    <md:Model.modelingAuthoritySet>urn:cimoxide:import:matpower</md:Model.modelingAuthoritySet>",
        "    <md:Model.profile>http://iec.ch/TC57/ns/CIM/GeographicalLocation-EU/3.0</md:Model.profile>",
        "    <md:Model.version>1</md:Model.version>",
        f'    <md:Model.DependentOn rdf:resource="{eq_model}"/>',
        "  </md:FullModel>",
        f'  <cim:CoordinateSystem rdf:ID="_{cs}">',
        f"    <cim:IdentifiedObject.mRID>{cs}</cim:IdentifiedObject.mRID>",
        "    <cim:IdentifiedObject.name>WGS84</cim:IdentifiedObject.name>",
        "    <cim:CoordinateSystem.crsUrn>urn:ogc:def:crs:EPSG::4326</cim:CoordinateSystem.crsUrn>",
        "  </cim:CoordinateSystem>",
    ]
    missing = 0
    for sub, name in subs:
        m = re.search(r"(\d+)$", name)
        bus = int(m.group(1)) if m else None
        if bus not in buses.index:
            missing += 1
            continue
        x, y = buses.loc[bus, "x"], buses.loc[bus, "y"]
        loc, pt = uid("loc", sub), uid("pt", sub)
        out += [
            f'  <cim:Location rdf:ID="_{loc}">',
            f"    <cim:IdentifiedObject.mRID>{loc}</cim:IdentifiedObject.mRID>",
            f"    <cim:IdentifiedObject.name>{escape(name)}</cim:IdentifiedObject.name>",
            f'    <cim:Location.CoordinateSystem rdf:resource="#_{cs}"/>',
            f'    <cim:Location.PowerSystemResources rdf:resource="#_{sub}"/>',
            "  </cim:Location>",
            f'  <cim:PositionPoint rdf:ID="_{pt}">',
            "    <cim:PositionPoint.sequenceNumber>1</cim:PositionPoint.sequenceNumber>",
            f"    <cim:PositionPoint.xPosition>{x:.6f}</cim:PositionPoint.xPosition>",
            f"    <cim:PositionPoint.yPosition>{y:.6f}</cim:PositionPoint.yPosition>",
            f'    <cim:PositionPoint.Location rdf:resource="#_{loc}"/>',
            "  </cim:PositionPoint>",
        ]
    out.append("</rdf:RDF>\n")
    gl = eq_path.with_name(eq_path.name.replace("_EQ.xml", "_GL.xml"))
    gl.write_text("\n".join(out))
    print(f"{gl}: {len(subs) - missing} substations located, {missing} without a bus id")


if __name__ == "__main__":
    main(*sys.argv[1:])
