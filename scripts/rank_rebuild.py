"""Optional reproducibility check for R382 and R383, independent of model access."""

import argparse
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import method_sample, rank_units, rank_units_crosscheck, rank_windows

h, q, need = rank_windows.h, rank_windows.q, rank_windows.need


class Metrics(method_sample.Reader):
    def __init__(self):
        need(method_sample.REV == q.REV)
        self.deadline = time.monotonic() + 1800
        self.remaining = 128 * 2**20
        self.files = q.inventory(
            json.loads(
                self.get(
                    f"api/datasets/phamquiluan/RCAEval/revision/{q.REV}?blobs=true",
                    8 * 2**20,
                )
            )
        )


def acquire(reader, base):
    need(h.digest(dict(sorted(reader.files.items()))) == q.MANIFEST)
    required = [
        k
        for k in reader.files
        if k == "cases.parquet" or k.endswith("/metrics.parquet")
    ]
    need(len(required) == 91 and sum(reader.files[k][0] for k in required) == 14246150)
    h.put(base / "manifest.json", reader.files)
    for name in required:
        dest = base / "files" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = reader.parquet(name)
        with dest.open("xb") as f:
            f.write(data)


def check(base):
    for source in (rank_windows, rank_units):
        item = source.collect(base)
        need(h.digest(item) == source.DIGEST and item == h.get(source.DOC))
    independent = rank_units_crosscheck.verify(base)
    need(independent == h.get(rank_units.DOC.with_name("RANK_UNITS_CROSSCHECK.json")))
    return independent


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument("--local", type=Path)
    action.add_argument("--fetch", action="store_true")
    args = cli.parse_args()
    if args.fetch:
        with TemporaryDirectory(prefix="rca-metrics-") as folder:
            acquire(Metrics(), Path(folder))
            report = check(Path(folder))
    else:
        report = check(args.local)
    print(h.encode(report))
