"""Build a day of a case, hour by hour, as one set of IGMs with an SSH and an SV
per hour: the equipment, topology and locations once, the state 24 times.

    .venv/bin/python make_day.py de_eu_day 2035-04-20 -- --min-kv 220 --countries AT,CH,...

With --real the day is a past one as measured (build_case.py --snapshot):

    .venv/bin/python make_day.py de_eu_real_day 2025-11-19 --real -- --min-kv 220 --countries AT,CH,...

Otherwise each hour is the case run_all.sh builds with --hour, the hour of eGon's year
that the date and hour give (eGon2035 counts its 8,760 hours from 1 January,
read here as UTC). All hours are built under one name, so that the converters
give their objects the same ids, each in a folder of its own under
out/<name>_hours/ (run_all.sh with $EURIGRID_OUT), --jobs of them at once; the
EQ, TP, GL, DY, boundary and common files must come out the same each hour, which is
checked, and are kept once.

Per IGM and hour, the SSH and SV are written as
out/<name>_igm/<CC>/<name>_<CC>_<yyyymmddThhmmZ>_{SSH,SV}.xml, each with its
hour as Model.scenarioTime and model ids of its own; each SV depends on its
hour's SSH, and the TP on that of the hour whose SSH stays (--keep).
"""
import argparse
import datetime as dt
import hashlib
import os
import re
import shutil
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

OUT = Path(__file__).parent / "out"
STATE = ("SSH", "SV")


def model_id(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "urn:eurigrid:" + "/".join(map(str, parts))))


def header(text):
    m = re.search(r"<md:FullModel rdf:about=\"urn:uuid:([^\"]+)\">.*?</md:FullModel>", text, re.S)
    return m


def body(path):
    """A file's text without its header, whose ids differ by hour only where its content does."""
    text = path.read_text()
    return text[: header(text).start()] + text[header(text).end():]


def digest(path):
    return hashlib.sha256(body(path).encode()).hexdigest()


def kind(path):
    return path.stem.rsplit("_", 1)[1]


def restate(text, about, time, depends):
    """`text` with its header's id `about`, its scenario time `time`, and each
    DependentOn mapped by `depends` (old id -> new)."""
    h = header(text)
    block = h.group(0)
    block = block.replace(f'rdf:about="urn:uuid:{h.group(1)}"', f'rdf:about="urn:uuid:{about}"', 1)
    block = re.sub(r"<md:Model.scenarioTime>[^<]*</md:Model.scenarioTime>",
                   f"<md:Model.scenarioTime>{time}</md:Model.scenarioTime>", block)
    for old, new in depends.items():
        block = block.replace(f'rdf:resource="urn:uuid:{old}"', f'rdf:resource="urn:uuid:{new}"')
    return text[: h.start()] + block + text[h.end():]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name")
    ap.add_argument("date", help="the day, yyyy-mm-dd: its year only names it, eGon's hours are of one year")
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--keep", type=int, default=12, help="the hour whose SSH and SV stay CGMES (default 12)")
    ap.add_argument("--jobs", type=int, default=4,
                    help="hours built at once (default 4; each takes some 1.5 GB at its peak)")
    ap.add_argument("--real", action="store_true",
                    help="the day as measured (build_case.py --snapshot), not eGon2035's")
    ap.add_argument("--pack-only", action="store_true", help="only pack a day already built with every hour's SSH and SV")
    ap.epilog = "after --: build_case.py's arguments, as run_all.sh passes them on"
    argv = sys.argv[1:]
    cut = argv.index("--") if "--" in argv else len(argv)
    args = ap.parse_args(argv[:cut])
    build = argv[cut + 1:]
    day = dt.date.fromisoformat(args.date)
    first = (day - dt.date(day.year, 1, 1)).days * 24

    built = OUT / f"{args.name}_igm"
    if args.pack_only:
        return pack(built, args.name, day, args.keep)
    if args.real:  # once, before the hours run side by side
        from fetch_snapshot import fetch
        fetch(args.date)
    work = OUT / f"{args.name}_hours"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    digests = {}  # hour -> {shared file: its digest}

    def build_hour(h):
        """Hour `h` built in a folder of its own, its IGMs left in work/<hh>."""
        stamp = dt.datetime.combine(day, dt.time(h), dt.timezone.utc)
        which = ["--snapshot", f"{stamp:%Y-%m-%dT%H:%MZ}"] if args.real else ["--hour", str(first + h)]
        place = work / f"build-{h:02d}"
        place.mkdir()
        log = place / "build.log"
        with log.open("w") as out:
            done = subprocess.run(["./run_all.sh", args.name, *which, *build],
                                  cwd=Path(__file__).parent, stdout=out, stderr=subprocess.STDOUT,
                                  env={**os.environ, "EURIGRID_OUT": str(place)})
        if done.returncode:
            tail = log.read_text().splitlines()[-15:]
            raise RuntimeError(f"{stamp:%H:%M} ({' '.join(which)}) failed:\n" + "\n".join(tail))
        here = work / f"{h:02d}"
        shutil.move(place / f"{args.name}_igm", here)
        shutil.rmtree(place)
        shared = [f for f in here.rglob("*.xml") if kind(f) not in STATE]
        digests[h] = {f.relative_to(here): digest(f) for f in shared}
        if h:  # hour 0's are kept, if the others' are the same
            for f in shared:
                f.unlink()
        print(f"== {stamp:%Y-%m-%d %H:%M}Z: {' '.join(which)} built", flush=True)

    # The hours side by side, each in its own folder under the same name, so that the
    # converters give their objects the same ids.
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        try:
            list(pool.map(build_hour, range(args.hours)))
        except RuntimeError as failed:
            pool.shutdown(cancel_futures=True)
            sys.exit(str(failed))

    kept = digests[0]
    for h in range(1, args.hours):
        stamp = dt.datetime.combine(day, dt.time(h), dt.timezone.utc)
        if set(digests[h]) != set(kept):
            sys.exit(f"{stamp:%H:%M} has other files than 00:00: {sorted(set(digests[h]) ^ set(kept))[:5]}")
        for rel, found in digests[h].items():
            if found != kept[rel]:
                sys.exit(f"{rel} at {stamp:%H:%M} differs from 00:00: the hours do not share it")

    # One set: the hour-0 files with every hour's state, in place of any before.
    shutil.rmtree(built, ignore_errors=True)
    first_dir = work / "00"
    keep = f"{dt.datetime.combine(day, dt.time(args.keep)):%Y%m%dT%H%MZ}"
    for f in sorted(first_dir.rglob("*.xml")):
        rel = f.relative_to(first_dir)
        if kind(f) in STATE:
            continue
        target = built / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        text = f.read_text()
        if kind(f) == "TP":
            ssh = (first_dir / rel).with_name(f.name.replace("_TP.xml", "_SSH.xml"))
            text = restate(text, header(text).group(1), "1970-01-01T00:00:00Z",
                           {header(ssh.read_text()).group(1): model_id(args.name, "model", f.parent.name, "SSH", keep)})
        target.write_text(text)
    for h in range(args.hours):
        stamp = dt.datetime.combine(day, dt.time(h), dt.timezone.utc)
        time, tag = f"{stamp:%Y-%m-%dT%H:%M:%SZ}", f"{stamp:%Y%m%dT%H%MZ}"
        here = work / f"{h:02d}"
        for ssh in sorted(here.rglob("*_SSH.xml")):
            sv = ssh.with_name(ssh.name.replace("_SSH.xml", "_SV.xml"))
            country = ssh.parent.name
            ssh_text, sv_text = ssh.read_text(), sv.read_text()
            old_ssh = header(ssh_text).group(1)
            new_ssh = model_id(args.name, "model", country, "SSH", tag)
            new_sv = model_id(args.name, "model", country, "SV", tag)
            for f, text, about, depends in ((ssh, ssh_text, new_ssh, {}),
                                            (sv, sv_text, new_sv, {old_ssh: new_ssh})):
                target = built / f.relative_to(here)
                target = target.with_name(target.name.replace(f"_{kind(f)}.xml", f"_{tag}_{kind(f)}.xml"))
                target.write_text(restate(text, about, time, depends))
    shutil.rmtree(work)
    pack(built, args.name, day, args.keep)


OBJECT = re.compile(r'<cim:(\w+) rdf:(?:ID="_|about="#_)([^"]+)">(.*?)</cim:\1>', re.S)
PROP = re.compile(r'<cim:(\w+\.\w+)(?: rdf:resource="#_([^"]+)" />|>([^<]*)</cim:[\w.]+>)')


def values(path):
    """(class, mRID, attribute) -> value of every attribute in an SSH or SV file."""
    out = {}
    for cls, mrid, body in OBJECT.findall(path.read_text()):
        for attr, ref, val in PROP.findall(body):
            out[cls, mrid, attr] = ref or val
    return out


def number(v):
    return {"true": 1.0, "false": 0.0}.get(v) if v in ("true", "false") else float(v)


def pack(built, name, day, keep):
    """Write the day's state as <name>_day.parquet, one row per object,
    attribute and hour, for the attributes that change over the day, and
    keep the SSH and SV of hour `keep` only, so the CGMES set is one hour."""
    import pandas as pd

    rows = []
    for igm in sorted(d for d in built.iterdir() if d.is_dir()):
        country = igm.name
        hours = {}
        for prof in STATE:
            for f in sorted(igm.glob(f"*_{prof}.xml")):
                tag = f.stem.rsplit("_", 2)[1]
                hours.setdefault(tag, {}).update({(prof, *k): v for k, v in values(f).items()})
        if not hours:
            continue
        keys = set().union(*hours.values())
        for key in sorted(keys):
            series = [h.get(key) for h in hours.values()]
            if len(set(series)) == 1:
                continue
            try:
                nums = [number(v) if v is not None else float("nan") for v in series]
            except ValueError:
                sys.exit(f"{country} {key} changes over the day and is not a number: {set(series)}")
            for tag, v in zip(hours, nums):
                rows.append((tag, country, *key, v))
    df = pd.DataFrame(rows, columns=["time", "igm", "profile", "class", "mrid", "attribute", "value"])
    df["time"] = pd.to_datetime(df.time, format="%Y%m%dT%H%MZ", utc=True)
    for c in ("igm", "profile", "class", "mrid", "attribute"):
        df[c] = df[c].astype("category")
    df = df.sort_values(["attribute", "mrid", "time"], kind="stable")
    path = built / f"{name}_day.parquet"
    # Uncompressed: the release zip compresses it better so (6.7 MB against 7.6 with zstd
    # inside), and a reader needs no codec (cimlens reads it in WebAssembly).
    df.to_parquet(path, compression=None, index=False)
    print(f"wrote {path}: {len(df)} values, {df.attribute.nunique()} attributes,"
          f" {df.mrid.nunique()} objects, {df.time.nunique()} hours, {path.stat().st_size / 1e6:.1f} MB")
    print(df.groupby("attribute", observed=True).mrid.nunique().to_string())

    tag = f"{dt.datetime.combine(day, dt.time(keep)):%Y%m%dT%H%MZ}"
    for f in built.rglob("*.xml"):
        if kind(f) in STATE and f"_{tag}_" not in f.name:
            f.unlink()
    print(f"kept the SSH and SV of {tag}")


if __name__ == "__main__":
    main()
