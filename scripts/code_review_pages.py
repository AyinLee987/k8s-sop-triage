"""R406. Prepare blind RE3-TT inputs with the same 600/60 cut and visibility as R405."""

import hashlib
import json
import re
import time
from io import BytesIO

from scripts import ticket_trace as traces
from scripts import ticket_trace_check as checked

tt, h, need = traces.tt, traces.h, traces.need
source = tt.source
REV = "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"
INVENTORY = "78f08ee0948542b88fa86b1d5f839c5b36109f2855b4b1e475cfdcbbfc1faf61"
DOC = traces.DOC.with_name("CODE_REVIEW_PAGES.json")
DIGEST = "3140e25f2f43c57c7c0b84bd1317a28b21cd058032ffbf8eef2fb4abdcacacb0"
SEED = 202701406
CAP = 1024 * 2**20


def inventory(api):
    need(api["sha"] == REV)
    files = {}
    for r in api["siblings"]:
        name = r["rfilename"]
        if name == "cases.parquet" or re.fullmatch(
            r"re3tt_[a-zA-Z0-9_.-]+/(?:metrics|traces)\.parquet", name
        ):
            need(name not in files and 0 < r["size"] == r["lfs"]["size"])
            files[name] = [r["size"], r["lfs"]["sha256"]]
    return files


class Reader(source.Reader):
    def __init__(self, saved=None):
        need(REV == source.REV == tt.q.REV)
        self.deadline = time.monotonic() + 1800
        self.remaining = CAP
        if saved is None:
            self.files = inventory(
                json.loads(
                    self.get(
                        f"api/datasets/phamquiluan/RCAEval/revision/{REV}?blobs=true",
                        8 * 2**20,
                    )
                )
            )
        else:
            self.remaining = saved["remaining"]
            need(0 < self.remaining <= CAP - 8 * 2**20)
            self.files = saved["files"]
        need(
            len(self.files) == 61
            and h.digest(dict(sorted(self.files.items()))) == INVENTORY
        )


def order(raw):
    need(len(set(raw)) == len(raw) == 30)

    def rank(s):
        return hashlib.sha256(f"code{SEED}/{s}".encode()).digest()

    return {f"c{i:03}": v for i, v in enumerate(sorted(raw, key=rank), 1)}


def index(reader, fields):
    import pandas as pd

    df = pd.read_parquet(
        BytesIO(reader.parquet("cases.parquet")), columns=["case", "dataset", *fields]
    )
    df = df.loc[df.dataset == "RE3-TT"].set_index("case")
    names = order(list(df.index))
    need(
        all(
            v + "/" + k + ".parquet" in reader.files
            for v in names.values()
            for k in ("metrics", "traces")
        )
    )
    return names, df


def visible(page):
    return {k: page[k] for k in ("samples", "metrics", "trace")}


def finish(names, pages):
    fingerprints = {}
    out = {}
    for k, raw in sorted(pages.items()):
        seen = h.digest(visible(raw))
        duplicate = fingerprints.setdefault(seen, k)
        failures = []
        if min(raw["samples"]) < 30:
            failures.append("samples")
        if len(raw["metrics"]) < 20:
            failures.append("metrics")
        failures += traces.reasons(raw["trace"], raw["spans"])
        if duplicate != k:
            failures.append("duplicate")
        out[k] = {
            **raw,
            "emitter": traces.emitter(raw["trace"], names),
            "duplicate": duplicate if duplicate != k else None,
            "eligible": not failures,
            "reasons": failures,
        }
    return out


def read(reader, stem, meta):
    import pandas as pd

    cut = int(meta["inject_time"])
    m = pd.read_parquet(BytesIO(reader.parquet(stem + "/metrics.parquet")))
    need(len(m) == meta["n_timesteps"])
    names = sorted(tt.q.candidates(m.columns))
    need(names and all(tt.SERVICE.fullmatch(v) for v in names))
    metrics = traces.t.prefix.metric_page(m, cut)
    del m
    x = pd.read_parquet(
        BytesIO(reader.parquet(stem + "/traces.parquet")), columns=tt.COLUMNS
    )
    need(len(x) == meta["n_traces"])
    result = traces.extract(x, cut, names)
    checked.check(x, cut, result)
    del x
    raw = {f: result[f] for f in ("trace", "spans", "discarded", "status", "masked")}
    raw.update({f: metrics[f] for f in ("samples", "metrics", "tiny")})
    h.safe(h.encode(raw))
    return {"names": names, "page": raw}


def collect(reader=None, callback=None):
    import numpy as np
    import pandas as pd
    import pyarrow as pa

    need(
        (pd.__version__, np.__version__, pa.__version__) == ("2.3.3", "2.3.5", "24.0.0")
    )
    reader = reader if reader is not None else Reader()
    order, df = index(reader, ["n_timesteps", "n_traces", "inject_time"])
    observations = {}
    for k, stem in order.items():
        row = read(reader, stem, df.loc[stem])
        observations[k] = row
        if callback:
            callback(k, row, reader.remaining)
    names = sorted({name for v in observations.values() for name in v["names"]})
    pages = finish(names, {k: v["page"] for k, v in observations.items()})
    return {
        "revision": REV,
        "manifest": INVENTORY,
        "order": h.digest(order),
        "services": names,
        "pages": pages,
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["revision"] == REV and d["manifest"] == INVENTORY)
    pages = d["pages"]
    need(sorted(pages) == [f"c{i:03}" for i in range(1, 31)])
    names = d["services"]
    need(names == sorted(set(names)) and all(tt.SERVICE.fullmatch(v) for v in names))
    need(pages == finish(names, pages))
    for p in pages.values():
        need(len(p["trace"]) <= 20 and len(p["metrics"]) <= 20)
        need(0 <= p["status"] <= sum(p["spans"]))
        need(all(traces.windows.delta(a, b) == v for _, _, a, b, v in p["trace"]))
        need(p["masked"] == sum(x[1].startswith("op_") for x in p["trace"]))
        need(all(m.split("_")[0].replace("-db", "") in names for m, _ in p["metrics"]))
    return d


if __name__ == "__main__":
    verified()
    need(h.digest(collect()) == DIGEST)
