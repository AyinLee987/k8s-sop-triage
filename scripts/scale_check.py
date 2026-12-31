"""R404. Audit the standard deviation fallback, keeping the original candidate mask."""

from scripts import handoff_windows as source

h, need = source.h, source.need
t = source.t
rank = t.base.rank
DOC = t.DOC.with_name("SCALE_CHECK.json")
DIGEST = "7b8121d7ab62f705a466bdcf1058e7266b3f003eebb98b274793b4520a79268c"
METHODS = ("base", "shift", "drop", "floor")


def assess(names, a, b):
    import numpy as np

    n = len(a)
    need(
        n > 0
        and len(names) == a.shape[1] == b.shape[1]
        and a.dtype == b.dtype == np.float64
    )
    eps = np.finfo(np.float64).eps
    q1, center, q3 = np.percentile(a, [25, 50, 75], axis=0)
    width = q3 - q1
    tiny = width < 10 * eps
    mask = (np.ptp(a, axis=0) > 0) & (np.ptp(b, axis=0) > 0)
    old = a.std(axis=0, ddof=0)
    valid = mask & (~tiny | (np.isfinite(old) & (old > 0)))
    selected = valid & tiny
    shifted = a - a[0, :]
    var = np.var(shifted, axis=0, ddof=0)
    sd = np.sqrt(var)
    mean = a.mean(axis=0)
    upper = n * eps * var + (n * mean * eps) ** 2
    close = selected & (var <= upper)
    limit = np.abs(mean) * 0.5
    bounded = close & (limit > sd)
    need((sd[selected] > 0).all() and np.isfinite(sd[selected]).all())
    base = np.where(tiny, old, width)
    divisors = {
        "base": base,
        "shift": np.where(selected, sd, base),
        "drop": base,
        "floor": np.where(bounded, limit, base),
    }
    gap = b.max(axis=0) - center
    boards = {}
    positions = {}
    for arm in METHODS:
        use = valid & ~close if arm == "drop" else valid
        values = np.divide(gap, divisors[arm], out=np.zeros_like(gap), where=use)
        need(np.isfinite(values[use]).all())
        order = sorted((int(i) for i in np.flatnonzero(use)), key=lambda i: -values[i])
        boards[arm] = [[names[i], round(float(values[i]), 3)] for i in order[:20]]
        positions[arm] = {j: i for i, j in enumerate(order, 1)}
    flags = []
    for j in np.flatnonzero(selected):
        x = a[:, j]
        lo, hi = x.min(), x.max()
        flags.append(
            {
                "name": names[j],
                "samples": n,
                "low": float(lo),
                "high": float(hi),
                "one_step": bool(np.nextafter(lo, np.inf) == hi),
                "mean": float(mean[j]),
                "median": float(center[j]),
                "peak": float(b[:, j].max()),
                "sd": float(old[j]),
                "centered_sd": float(sd[j]),
                "ratio": float(old[j] / sd[j]),
                "upper": float(upper[j]),
                "constant": bool(close[j]),
                "bounded": bool(bounded[j]),
                "ranks": {k: v.get(int(j)) for k, v in positions.items()},
            }
        )
    return {"boards": boards, "flags": flags}


def collect(progress=None):
    import numpy as np
    import pandas as pd
    import pyarrow as pa

    need(
        (pd.__version__, np.__version__, pa.__version__) == ("2.3.3", "2.3.5", "24.0.0")
    )
    reader = t.r.Reader()
    meta = t.r.index(reader, ["n_timesteps", "inject_time"])
    ref = source.verified()
    need(meta.keys() == ref["pages"].keys())
    output = {}
    for k, record in meta.items():
        df = t.r.a.read(reader, record["case"] + "/metrics.parquet", None).to_pandas()
        need(len(df) == record["n_timesteps"])
        cut = int(record["inject_time"])
        output[k] = {}
        for w, page in ref["pages"][k].items():
            window = df.loc[(df.time >= cut - 600) & (df.time < cut + int(w))]
            names, a, b = t.m._pool(window, cut, page["samples"])
            mult = np.ones(len(names))
            trial = assess(names, a * mult, b * mult)
            need(trial["boards"]["base"] == page["metrics"])
            output[k][w] = trial
        if progress:
            progress(k)
    return {"source": source.DIGEST, "items": output}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["source"] == source.DIGEST)
    ref = source.verified()
    items = data["items"]
    need(items.keys() == ref["pages"].keys())
    for k, cases in items.items():
        need(tuple(cases) == source.PERIODS)
        for w, entry in cases.items():
            boards = entry["boards"]
            need(boards["base"] == ref["pages"][k][w]["metrics"])
            need(tuple(boards) == METHODS)
            for board in boards.values():
                need(
                    len(board) <= 20 and len({name for name, _ in board}) == len(board)
                )
                need(
                    all(
                        name.split("_")[0].replace("-db", "") in ref["services"]
                        for name, _ in board
                    )
                )
            for v in entry["flags"]:
                need(not v["bounded"] or v["constant"])
                need((v["ranks"]["drop"] is None) == v["constant"])
                for arm, i in v["ranks"].items():
                    if i and i <= 20:
                        need(boards[arm][i - 1][0] == v["name"])
    return items


if __name__ == "__main__":
    verified()
    need(h.digest(collect(print)) == DIGEST)
