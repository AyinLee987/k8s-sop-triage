"""R402. Rebuild the rankings without asking for injection labels or old grades."""

from concurrent.futures import ThreadPoolExecutor

from scripts import alert_transfer as r
from scripts import early_metrics as m
from scripts import early_spans as s

base, h, need = s.base, r.h, r.need
DOC = base.DOC.with_name("EARLY_RANKING.json")
DIGEST = "e82abca6d3f89ae52d38614a507e21db6ecc2ac8d2c2fa41e671d462ba53a2d4"
SOURCE = [r.q.MANIFEST, base.DIGEST]


def collect(progress=None):
    import numpy as np
    import pandas as pd
    import pyarrow as pa

    need(
        (pd.__version__, np.__version__, pa.__version__) == ("2.3.3", "2.3.5", "24.0.0")
    )
    reader = r.Reader()
    refs = base.verified()
    services = base.rpc.tables.keys()
    meta = r.index(reader, ["inject_time", "n_traces", "n_timesteps"])
    need(refs.keys() == meta.keys())
    columns = [c for c in r.COLUMNS if c != "traceID"]
    pool = set()
    items = {}

    def fetch(key):
        name = meta[key]["case"]
        metrics = r.a.read(reader, name + "/metrics.parquet", None)
        spans = r.a.read(reader, name + "/traces.parquet", columns)
        return metrics, spans

    # Only one downloading thread. Discard the raw tables after each case.
    keys = list(meta)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(fetch, keys[0])
        for index, key in enumerate(keys):
            data, traces = pending.result()
            if index + 1 < len(keys):
                pending = executor.submit(fetch, keys[index + 1])
            row = meta[key]
            need(
                data.num_rows == row["n_timesteps"]
                and traces.num_rows == row["n_traces"]
            )
            seen = r.q.candidates(data.column_names)
            need(seen <= set(services))
            pool.update(seen)
            cut = int(row["inject_time"])
            need(cut == row["inject_time"])
            metrics = m.extract(data.to_pandas(), cut, services, refs[key]["std"])
            traces = s.extract(traces.to_pandas(), cut, services, refs[key]["top"])
            items[key] = {w: {"metric": metrics[w], **traces[w]} for w in metrics}
            if progress:
                progress(key)
            del data, traces
    need(sorted(pool) == services)
    return {"sources": SOURCE, "services": services, "items": items}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["sources"] == SOURCE)
    items = d["items"]
    refs = base.verified()
    need(d["services"] == base.rpc.tables.keys() and items.keys() == refs.keys())
    for k, windows in items.items():
        need(set(windows) == {str(t) for t in s.SECONDS})
        for w, row in windows.items():
            need(set(row["trace"]) == set(s.ARMS))
            for p in [row["metric"], *row["trace"].values()]:
                need(p["pick"] is None or p["pick"] in d["services"])
            for name, p in row["trace"].items():
                if p["reason"] == "empty":
                    continue
                need(p["low"] == any((v or 0) < 10 for v in p["requests"]))
                for i, n in enumerate(p["requests"]):
                    if n:
                        need(0 <= p["errors"][i] <= p["known"][i] <= n)
                if w == "600" and name == "start_old":
                    need(all(p[x] == v for x, v in refs[k]["top"].items()))
        metric = windows["600"]["metric"]
        need(
            metric["legacy_changed"]
            == any(metric[x] != refs[k]["std"][x] for x in m.EMPTY)
        )
    return items


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args()
    print(len(verified()))
    if args.rebuild:
        need(h.digest(collect(print)) == DIGEST)
