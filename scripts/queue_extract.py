"""R329. Regenerate aggregate pages from the pinned RCAEval Parquet snapshot.

The optional rebuild uses pandas, numpy and pyarrow. Reading a published result
needs none of them. See docs/HARNESS_TRANSFER.md for attribution and provenance.
"""

import hashlib
import json
import re
from pathlib import Path
from random import Random

from scripts import harness_session as h

REV = "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"
REFERENCE = "9ed64547c95d5753d3b7287633a466747975fa2e"
MANIFEST = "a94561bdd40d857d463d221489e143c4c681cfb325cd73303b9fb9f950d3bbc4"
SEED = 202612329
WINDOW = 600
N = 90


def need(ok):
    if not ok:
        raise ValueError("R329 record validation failed")


def inventory(blobs):
    files = {
        x["rfilename"]: [x["size"], x["lfs"]["sha256"]]
        for x in blobs["siblings"]
        if x["rfilename"] == "cases.parquet"
        or re.fullmatch(
            r"re2ob_[a-zA-Z0-9_-]+_[0-9]+/(metrics|traces)[.]parquet", x["rfilename"]
        )
    }
    ordered = dict(sorted(files.items()))
    need(
        blobs["sha"] == REV
        and len(files) == 1 + 2 * N
        and h.digest(ordered) == MANIFEST
    )
    return ordered


def verify(root, manifest):
    need(h.digest(dict(sorted(manifest.items()))) == MANIFEST)
    for name, (size, digest) in manifest.items():
        p = root / name
        need(
            p.stat().st_size == size
            and hashlib.sha256(p.read_bytes()).hexdigest() == digest
        )


def candidates(columns):
    return {
        str(c).split("_")[0].replace("-db", "")
        for c in columns
        if c not in ("time", "time.1") and not c.endswith("_latency-50")
    }


def ranking(frame, split):
    """Reimplement RE2 metric ordering, using distinct pre/post variability masks."""
    import numpy as np

    names = [
        s
        for s in frame.columns
        if s not in ("time", "time.1") and not s.endswith("_latency-50")
    ]
    values = frame[names].replace([np.inf, -np.inf], np.nan).ffill().fillna(0)
    early = frame.time < split
    baseline = values[early].tail(WINDOW)
    active = values[~early].head(WINDOW)
    need(not baseline.empty and not active.empty)

    def array(chunk):
        data = chunk.to_numpy(dtype=float, copy=True)
        data[:, [s.endswith("_mem") for s in names]] /= 1e6
        return data

    a, b = array(baseline), array(active)
    variable = (np.ptp(a, axis=0) > 0) & (np.ptp(b, axis=0) > 0)
    q1, mid, q3 = np.percentile(a, [25, 50, 75], axis=0)
    width = q3 - q1
    # Match the constant-scale convention used by RobustScaler.
    width[width < 10 * np.finfo(float).eps] = 1
    scores = (b.max(axis=0) - mid) / width
    order = sorted((i for i, x in enumerate(variable) if x), key=lambda i: -scores[i])
    rows = [
        {
            "name": names[i].replace("_latency-90", "_latency"),
            "score": round(float(scores[i]), 3),
        }
        for i in order[:20]
    ]
    return rows, [len(a), len(b)]


def trace_summary(frame, split):
    """Use span start times, not the display-time column or incident end dates."""
    import pandas as pd

    t = frame["startTime"] / 1e6
    use = (t >= split - WINDOW) & (t < split + WINDOW)
    x = frame.loc[use, ["serviceName", "operationName"]].copy()
    x["after"] = t[use] >= split
    x["ms"] = frame.loc[use, "duration"] / 1000
    code = pd.to_numeric(frame.loc[use, "statusCode"], errors="coerce")
    x["errors"] = (code != 0) & ~code.between(200, 399)
    has_status = bool(code.notna().any())
    rows = []
    for (service, operation), series in x.groupby(
        ["serviceName", "operationName"], sort=False, dropna=False
    ):
        need(
            re.fullmatch("[a-zA-Z0-9_-]+", str(service))
            and re.fullmatch(r"[A-Za-z0-9/._-]+", str(operation))
        )

        def summary(sel, series=series):
            part = series[series.after == sel]
            if part.empty:
                return None
            p50, p90 = part.ms.quantile([0.5, 0.9])
            out = {
                "requests": len(part),
                "p50_ms": round(float(p50), 2),
                "p90_ms": round(float(p90), 2),
            }
            if has_status:
                out["errors"] = int(part.errors.sum())
            return out

        before, after = summary(False), summary(True)
        change = 0.0
        if before and after:
            change = after["p90_ms"] / max(before["p90_ms"], 0.001)
            if has_status:
                change += 10 * (
                    after["errors"] / after["requests"]
                    - before["errors"] / before["requests"]
                )
        rows.append(
            {
                "service": str(service),
                "operation": str(operation),
                "before": before,
                "after": after,
                "change": round(change, 2),
            }
        )
    rows.sort(key=lambda r: r["change"], reverse=True)
    return rows[:20], [len(x) - int(x.after.sum()), int(x.after.sum())]


def source_order(index):
    keys = sorted(index.loc[index.dataset == "RE2-OB", "case"].tolist())
    need(len(set(keys)) == len(keys) == N)
    Random(SEED).shuffle(keys)
    return {f"q{i:03d}": key for i, key in enumerate(keys, 1)}


def extract(folder, manifest):
    import pandas as pd
    import pyarrow.parquet as pq

    verify(folder, manifest)
    cases = pd.read_parquet(folder / "cases.parquet")
    items = source_order(cases)
    index = cases.set_index("case")
    pool = set()
    for key in items.values():
        pool.update(
            candidates(pq.ParquetFile(folder / key / "metrics.parquet").schema.names)
        )
    pages, truth = {}, {}
    for anon, key in items.items():
        row = index.loc[key]
        split = int(row.inject_time)
        m = pd.read_parquet(folder / key / "metrics.parquet")
        tr = pd.read_parquet(
            folder / key / "traces.parquet",
            columns=[
                "startTime",
                "duration",
                "statusCode",
                "serviceName",
                "operationName",
            ],
        )
        need(
            len(m) == row.n_timesteps
            and len(tr) == row.n_traces
            and m.time.is_monotonic_increasing
        )
        metrics, counts = ranking(m, split)
        trace, spans = trace_summary(tr, split)
        for v in trace:
            if (
                v["service"] == "frontendservice"
                and "frontend" in pool
                and "frontendservice" not in pool
            ):
                v["service"] = "frontend"
        pages[anon] = {
            "services": sorted(pool),
            "metrics": metrics,
            "trace": trace,
            "samples": counts,
            "spans": spans,
        }
        truth[anon] = {"service": row.root_cause_service, "fault": row.fault}
    return {
        "data_revision": REV,
        "reference": REFERENCE,
        "manifest": MANIFEST,
        "pages": pages,
        "truth_digest": h.digest(truth),
    }, truth


if __name__ == "__main__":
    import sys

    base = Path(sys.argv[1])
    obj, truth = extract(
        base / "files", json.loads((base / "manifest.json").read_text("utf8"))
    )
    print(h.digest(obj), h.digest(truth))
