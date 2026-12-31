"""R403. Rebuild complete prefix observations, independent of decisions and labels."""

import re
from concurrent.futures import ThreadPoolExecutor

from scripts import early_ranking as t

s, r, need, h = t.s, t.r, t.need, t.h
DOC = t.DOC.with_name("HANDOFF_WINDOWS.json")
DIGEST = "8024e76886c3b0116c56451935b7abf493cf6b577d82215a173e734cd766069c"
PERIODS = ("60", "180", "600")


def metrics(frame, cut, seconds, ref, services):
    rank = t.base.rank
    window = frame.loc[(frame.time >= cut - 600) & (frame.time < cut + seconds)]
    n = int((window.time < cut).sum())
    sizes = [n, len(window) - n]
    need(sizes == ref["samples"] and min(sizes) > 0)
    names, a, b = t.m._pool(window, cut, sizes)
    rows = rank.contrast(names, a, b, 1.0)["boards"]["std"]
    board = rank.unpack(names, rows)
    pairs = []
    for item in board:
        name = t.base.original.read([item])["service"]
        pairs.append((name if name in services else None, item["score"]))
    stats = t.base.summarize(pairs)
    need(all(stats[k] == ref[k] for k in ("best", "second", "pick", "ties", "reason")))
    need(board[0]["name"] == ref["metric"])
    return [[x["name"], x["score"]] for x in board]


def part(g):
    if not len(g):
        return None
    p50, p90 = g.ms.quantile([0.5, 0.9])
    return [
        len(g),
        round(float(p50), 2),
        round(float(p90), 2),
        int(g.known.sum()),
        int(g.error.sum()),
    ]


def delta(left, right):
    if not left or not right:
        return 0.0
    value = right[2] / max(left[2], 0.001)
    if left[3] and right[3]:
        value += 10 * (right[4] / right[3] - left[4] / left[3])
    return round(value, 2)


def board(frame, cut, seconds, names, ref):
    import pandas as pd

    end = frame.startTime + frame.duration - cut * s.US
    keep = (end >= -600 * s.US) & (end < seconds * s.US)
    x = frame.loc[keep, ["serviceName", "operationName"]].copy()
    x["after"] = end[keep] >= 0
    x["ms"] = frame.loc[keep, "duration"] / 1000
    code = pd.to_numeric(frame.loc[keep, "statusCode"], errors="coerce")
    x["known"] = code.notna()
    x["error"] = x.known & (code != 0) & ~code.between(200, 399)
    rows = []
    for (src, op), g in x.groupby(
        ["serviceName", "operationName"], sort=False, dropna=False
    ):
        need(
            re.fullmatch(r"[A-Za-z0-9_-]+", src)
            and re.fullmatch(r"[A-Za-z0-9/._-]+", op)
        )
        if src == "frontendservice" and "frontend" in names and src not in names:
            src = "frontend"
        left, right = part(g[~g.after]), part(g[g.after])
        rows.append([src, op, left, right, delta(left, right)])
    rows.sort(key=lambda z: -z[4])
    count = int(x.after.sum())
    need(ref["spans"] == [len(x) - count, count])
    return rows[:20]


def confirm(row, names, ref):
    items = row["metrics"]
    need(1 <= len(items) <= 20 and 1 <= len(row["trace"]) <= 20)
    need(row["samples"] == ref["metric"]["samples"])
    for field in ("metrics", "trace"):
        values = [v[-1] for v in row[field]]
        need(values == sorted(values, reverse=True))
    need(items[0] == [ref["metric"]["metric"], ref["metric"]["best"]])
    trace = row["trace"]
    for _, _, left, right, score in trace:
        need(delta(left, right) == score)
        for v in (left, right):
            if v:
                need(0 <= v[4] <= v[3] <= v[0] and v[0] > 0 and 0 <= v[1] <= v[2])
    top = ref["trace"]["end_known"]
    stats = t.base.summarize(
        [(t.base.rpc.tables.mapping(op, names), x) for _, op, _, _, x in trace]
    )
    need(all(stats[k] == top[k] for k in stats))
    need(trace[0][0] == top["source"])
    for i, name in ((0, "requests"), (2, "p90"), (3, "known"), (4, "errors")):
        need([v[i] if v else None for v in trace[0][2:4]] == top[name])
    h.safe(h.encode(row))


def collect(progress=None):
    import numpy as np
    import pandas as pd
    import pyarrow as pa

    need(
        (pd.__version__, np.__version__, pa.__version__) == ("2.3.3", "2.3.5", "24.0.0")
    )
    refs = t.verified()
    names = t.base.rpc.tables.keys()
    reader = r.Reader()
    meta = r.index(reader, ["inject_time", "n_traces", "n_timesteps"])
    keys = list(meta)
    need(meta.keys() == refs.keys())

    def fetch(k):
        name = meta[k]["case"]
        m = r.a.read(reader, name + "/metrics.parquet", None)
        tr = r.a.read(
            reader,
            name + "/traces.parquet",
            [col for col in r.COLUMNS if col != "traceID"],
        )
        need(
            m.num_rows == meta[k]["n_timesteps"] and tr.num_rows == meta[k]["n_traces"]
        )
        return m.to_pandas(), tr.to_pandas()

    out = {}
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(fetch, keys[0])
        for i, k in enumerate(keys):
            m, tr = pending.result()
            if i + 1 < len(keys):
                pending = pool.submit(fetch, keys[i + 1])
            cut = int(meta[k]["inject_time"])
            out[k] = {}
            for w in PERIODS:
                ref = refs[k][w]
                page = {
                    "samples": ref["metric"]["samples"],
                    "metrics": metrics(m, cut, int(w), ref["metric"], names),
                    "trace": board(tr, cut, int(w), names, ref),
                }
                confirm(page, names, ref)
                out[k][w] = page
            del m, tr
            if progress:
                progress(k)
    return {"source": t.DIGEST, "services": names, "pages": out}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["source"] == t.DIGEST)
    refs = t.verified()
    need(d["pages"].keys() == refs.keys() and d["services"] == t.base.rpc.tables.keys())
    for k, windows in d["pages"].items():
        need(tuple(windows) == PERIODS)
        for w, page in windows.items():
            confirm(page, d["services"], refs[k][w])
    return d


if __name__ == "__main__":
    verified()
    need(h.digest(collect(print)) == DIGEST)
