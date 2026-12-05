"""Download what countries.py needs into data/:

- osm-eur/: PyPSA-Eur's prebuilt OSM network, version 0.7 (Zenodo 18619025, ODbL)
- ppm/powerplants.csv: powerplantmatching's power plant list (PyPSA)
- geonames/<code>.txt: GeoNames places in each country of countries.COUNTRIES
  (CC BY 4.0)
"""
import io
import urllib.request
import zipfile
from pathlib import Path

from countries import COUNTRIES

DATA = Path(__file__).parent / "data"
ZENODO = "https://zenodo.org/api/records/18619025/files/{}/content"
PPM = "https://raw.githubusercontent.com/PyPSA/powerplantmatching/master/powerplants.csv"
GEONAMES = "https://download.geonames.org/export/dump/{}.zip"


def get(url):
    with urllib.request.urlopen(url, timeout=600) as r:
        return r.read()


def main():
    for name in ["buses", "lines", "transformers", "links", "converters"]:
        dest = DATA / "osm-eur" / f"{name}.csv"
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(get(ZENODO.format(f"{name}.csv")))
            print(dest)
    dest = DATA / "ppm" / "powerplants.csv"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(get(PPM))
        print(dest)
    for code in COUNTRIES:
        dest = DATA / "geonames" / f"{code}.txt"
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(io.BytesIO(get(GEONAMES.format(code)))) as z:
                dest.write_bytes(z.read(f"{code}.txt"))
            print(dest)

if __name__ == "__main__":
    main()
