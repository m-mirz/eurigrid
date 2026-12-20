"""Download a day's measured load, generation by type and cross-border flows
into data/snapshot/<date>/, for build_case.py --snapshot:

- Energy-Charts (Fraunhofer ISE, api.energy-charts.info; mostly ENTSO-E's
  transparency data): each country's load and generation by type, and the
  physical flows on its borders. No key needed.
- Elexon (data.elexon.co.uk): Great Britain's generation by fuel and the flow
  on each of its interconnectors; Energy-Charts' "uk" is Northern Ireland only.
- eSett (opendata.esett.com), the Nordic settlement: consumption and generation
  by type in each bidding zone of Sweden, Norway and Denmark.

    .venv/bin/python fetch_snapshot.py 2025-11-19
"""
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from countries import COUNTRIES

DATA = Path(__file__).parent / "data" / "snapshot"
EC = "https://api.energy-charts.info/{}?country={}&start={}&end={}"
ELEXON = ("https://data.elexon.co.uk/bmrs/api/v1/datasets/FUELHH"
          "?publishDateTimeFrom={}T00:00Z&publishDateTimeTo={}T01:00Z&format=json")
ESETT = "https://api.opendata.esett.com/{}?start={}T00:00:00.000Z&end={}T00:00:00.000Z&mba={}"
ESETT_WHAT = {"generation": "EXP16/Volumes", "consumption": "EXP15/Consumption"}
BIDDING_ZONES = {
    "SE1": "10Y1001A1001A44P", "SE2": "10Y1001A1001A45N", "SE3": "10Y1001A1001A46L", "SE4": "10Y1001A1001A47J",
    "NO1": "10YNO_1________2", "NO2": "10YNO_2________T", "NO3": "10YNO_3________J", "NO4": "10YNO_4________9",
    "NO5": "10Y1001A1001A48H", "DK1": "10YDK-1--------W", "DK2": "10YDK-2--------M",
}


def get(url, tries=8):
    """The JSON at `url`, or None where the service has nothing (400, 404)."""
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "python"}), timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return None
            wait = int(e.headers.get("Retry-After") or 0) or 10 * (k + 1)
        except (urllib.error.URLError, TimeoutError):
            wait = 5 * (k + 1)
        time.sleep(min(wait, 90))
    raise RuntimeError(f"no answer from {url}")


def fetch(day):
    """Fetch what is missing of `day` (a UTC date, YYYY-MM-DD); return its folder."""
    folder = DATA / day
    folder.mkdir(parents=True, exist_ok=True)
    d = date.fromisoformat(day)
    for code in ["DE", *COUNTRIES]:
        for what in ["public_power", "cbpf"]:
            dest = folder / f"{what}_{code}.json"
            if not dest.exists():
                # the days are local time: one more on each side holds the whole UTC day
                url = EC.format(what, {"GB": "uk"}.get(code, code.lower()), d - timedelta(1), d + timedelta(1))
                dest.write_text(json.dumps(get(url)))
                print(dest, flush=True)
    dest = folder / "elexon.json"
    if not dest.exists():
        dest.write_text(json.dumps(get(ELEXON.format(d, d + timedelta(1)))))
        print(dest, flush=True)
    for zone, mba in BIDDING_ZONES.items():
        for what, path in ESETT_WHAT.items():
            dest = folder / f"esett_{what}_{zone}.json"
            if not dest.exists():
                dest.write_text(json.dumps(get(ESETT.format(path, d, d + timedelta(1), mba))))
                print(dest, flush=True)
    return folder


if __name__ == "__main__":
    for day in sys.argv[1:]:
        fetch(day)
