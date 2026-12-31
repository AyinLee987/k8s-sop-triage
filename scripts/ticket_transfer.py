"""RE2-TT blind feasibility screen. Optional rebuild needs pandas and pyarrow."""

import argparse
import hashlib
import io
import json
import re
import time

from scripts import method_sample as source
from scripts import queue_sessions as queue
from scripts import rank_units

q, h, need = queue.source, queue.h, queue.need
DOC = queue.DOC / "TICKET_TRANSFER.json"
DIGEST = "265e878eb33eb03624c977944b6b9ced66225994a4c1fc46080fa270b639b5a2"
INVENTORY = "0a5a62fda913a8f5b8a2d3d806030e993ee28ab708248d6aa9aee463abe8df3a"
CAP = 1536 * 2**20
COLUMNS = ["serviceName", "operationName", "startTime", "duration", "statusCode"]
METRIC = re.compile(
    r"(?:istio-init|ts-[a-z0-9-]+)_(?:cpu|diskio|error|latency-50|latency-90|mem|socket|workload)"
)
SERVICE = re.compile(r"(?:istio-init|ts-[a-z0-9-]{1,60})")
VERB = r"(?:GET|POST|DELETE|PUT|OPTIONS|PATCH|HEAD)"
PLAIN = re.compile(r"(?:[A-Za-z][a-zA-Z0-9.]{0,80}|find ts\.[a-zA-Z]{1,50})")
HTTP = re.compile(
    VERB + r" /api/v[0-9](?:/(?:[a-zA-Z][a-zA-Z-]{0,45}|\{[a-zA-Z]{1,48}\})){1,12}"
)


def inventory(obj):
    need(obj["sha"] == q.REV == source.REV)
    picked = {}
    for r in obj["siblings"]:
        name = r["rfilename"]
        if name == "cases.parquet" or re.fullmatch(
            r"re2tt_[a-zA-Z0-9_-]+_[0-9]+/(metrics|traces)[.]parquet", name
        ):
            need(name not in picked and 0 < r["size"] == r["lfs"]["size"])
            picked[name] = [r["size"], r["lfs"]["sha256"]]
    need(len(picked) == 181 and h.digest(dict(sorted(picked.items()))) == INVENTORY)
    return picked


def select(names):
    def key(s):
        return hashlib.sha256(("tt386/" + s).encode()).digest()

    need(len(names) == len(set(names)) == 90)
    return {f"t{i:03d}": x for i, x in enumerate(sorted(names, key=key)[:12], 1)}


class Reader(source.Reader):
    def __init__(self):
        self.deadline = time.monotonic() + 1800
        self.remaining = CAP
        self.files = inventory(
            json.loads(
                self.get(
                    f"api/datasets/phamquiluan/RCAEval/revision/{q.REV}?blobs=true",
                    8 * 2**20,
                )
            )
        )


def safe_name(v, i):
    if (PLAIN.fullmatch(v) or HTTP.fullmatch(v)) and not re.search(
        r"\d{4}|(?:fault|inject|chaos|case|re2tt)", v, re.IGNORECASE
    ):
        return v
    return f"op_{i}"


def traces(data, split):
    import numpy as np
    import pandas as pd

    good = (
        np.isfinite(data["startTime"])
        & np.isfinite(data["duration"])
        & (data["duration"] >= 0)
        & data["serviceName"].notna()
        & data["operationName"].notna()
    )
    discarded = int((~good).sum())
    use = data.loc[good, COLUMNS].copy()
    need(all(SERVICE.fullmatch(s) for s in use.serviceName.unique()))
    names = list(use.operationName.unique())
    codes = {name: f"m{i}" for i, name in enumerate(names)}
    labels = {codes[v]: safe_name(v, i) for i, v in enumerate(names)}
    use["operationName"] = use["operationName"].map(codes)
    section = use.startTime.between(
        (split - 600) * 1e6, (split + 600) * 1e6, inclusive="left"
    )
    code = pd.to_numeric(use.loc[section, "statusCode"], errors="coerce")
    valid = int(code.notna().sum())
    # Avoid counting missing values as errors in partially instrumented traces.
    if valid < len(code):
        use["statusCode"] = np.nan
    summary, spans = q.trace_summary(use, split)
    need(sum(spans) == len(code))
    for entry in summary:
        entry["operation"] = labels[entry["operation"]]
    return (
        summary,
        spans,
        {
            "status_count": valid,
            "discarded": discarded,
            "operations": len(names),
            "masked": sum(v.startswith("op_") for v in labels.values()),
        },
    )


def front(frame, split):
    import numpy as np

    names, a, b = rank_units.pool(frame, split)
    rows, counts = q.ranking(frame, split)
    active = (np.ptp(a, axis=0) > 0) & (np.ptp(b, axis=0) > 0)
    l, u = np.percentile(a, [25, 75], axis=0)
    tiny = {
        k
        for k, keep, gap in zip(names, active, u - l, strict=True)
        if keep and gap < 10 * np.finfo(float).eps
    }
    return (
        rows,
        counts,
        {
            "zero_candidates": len(tiny),
            "zero_first": bool(rows and rows[0]["name"] in tiny),
        },
    )


def check(page):
    reasons = []
    if min(page["samples"]) < 30 or len(page["metrics"]) != 20:
        reasons.append("metrics")
    if min(page["spans"]) < 30:
        reasons.append("spans")
    trace = page["trace"]
    if not any(
        all(r[t] and r[t]["requests"] >= 30 for t in ("before", "after")) for r in trace
    ):
        reasons.append("support")
    if not trace or trace[0]["service"] not in page["services"]:
        reasons.append("unmapped")
    return reasons


def tied(rows, field):
    return len(rows) > 1 and rows[0][field] == rows[1][field]


def collect(reader=None, progress=None):
    import pandas as pd

    if reader is None:
        reader = Reader()
    need(h.digest(dict(sorted(reader.files.items()))) == INVENTORY)

    def fetch(name, cols=None):
        return pd.read_parquet(io.BytesIO(reader.parquet(name)), columns=cols)

    index = fetch(
        "cases.parquet", ["case", "dataset", "n_timesteps", "n_traces", "inject_time"]
    )
    index = index.loc[index.dataset == "RE2-TT"].set_index("case")
    order = select(list(index.index))
    pages, pool = {}, set()
    for k, item in order.items():
        meta = index.loc[item]
        split = int(meta.inject_time)
        frame = fetch(item + "/metrics.parquet")
        need(len(frame) == meta.n_timesteps and frame.time.is_monotonic_increasing)
        need(
            all(
                name in ("time", "time.1") or METRIC.fullmatch(name)
                for name in frame.columns
            )
        )
        pool.update(q.candidates(frame.columns))
        metrics, samples, meta_m = front(frame, split)
        del frame
        data = fetch(item + "/traces.parquet", COLUMNS)
        need(len(data) == meta.n_traces)
        trace, spans, meta_t = traces(data, split)
        del data
        pages[k] = {
            "metrics": metrics,
            "samples": samples,
            "trace": trace,
            "spans": spans,
            "metric_tie": tied(metrics, "score"),
            "trace_tie": tied(trace, "change"),
            **meta_m,
            **meta_t,
        }
        if progress:
            progress(k)
    need(all(SERVICE.fullmatch(name) for name in pool))
    for p in pages.values():
        p["services"] = sorted(pool)
        p["reasons"] = check(p)
        p["eligible"] = not p["reasons"]
    return {
        "inventory": INVENTORY,
        "revision": q.REV,
        "order": h.digest(order),
        "pages": pages,
        "ready": sum(x["eligible"] for x in pages.values()) >= 10,
    }


def verified():
    data = h.get(DOC)
    need(
        h.digest(data) == DIGEST
        and data["inventory"] == INVENTORY
        and data["revision"] == q.REV
    )
    pages = data["pages"]
    need(set(pages) == {f"t{i:03d}" for i in range(1, 13)})
    for p in pages.values():
        need(check(p) == p["reasons"] and p["eligible"] == (not p["reasons"]))
    need(data["ready"] == (sum(x["eligible"] for x in pages.values()) >= 10))
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args()
    result = verified()
    if args.rebuild:
        need(collect() == result)
    for k, p in result["pages"].items():
        print(k, p["eligible"], p["reasons"], p["samples"], p["spans"])
