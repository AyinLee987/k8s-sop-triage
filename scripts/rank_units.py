"""R383. Fixed-candidate metric rankings with controlled changes of scale."""

from scripts import rank_windows as windows

reg, h, q, need = windows.reg, windows.h, windows.q, windows.need
DOC = windows.DOC.with_name("RANK_UNITS.json")
DIGEST = "41a88703035cf4ecc5b3a869a2110125a8f6e213d7cdec7d4970cbe85a676f7d"
FACTORS = {"base": 1.0, "up": 1024.0, "down": 1.0 / 1024}
METHODS = ("raw", "std", "drop", "denominator", "both", "common")


def pool(frame, cut):
    import numpy as np

    columns = [
        s
        for s in frame.columns
        if s not in ("time", "time.1") and not s.endswith("_latency-50")
    ]
    values = frame[columns].replace([np.inf, -np.inf], np.nan).ffill().fillna(0)

    def normalized(slice_):
        data = slice_.to_numpy(dtype=float, copy=True)
        data[:, [s.endswith("_mem") for s in columns]] /= 1e6
        return data

    a = normalized(values[frame.time < cut].tail(q.WINDOW))
    b = normalized(values[frame.time >= cut].head(q.WINDOW))
    need(a.size and b.size)
    return [k.replace("_latency-90", "_latency") for k in columns], a, b


def ranked(scaled, mask):
    ids = sorted((int(i) for i in mask.nonzero()[0]), key=lambda i: -scaled[i])
    return [[i, round(float(scaled[i]), 3)] for i in ids[:20]]


def contrast(names, a, b, factor):
    import numpy as np

    need(
        factor in FACTORS.values()
        and len(names) == a.shape[1] == b.shape[1]
        and len(set(names)) == len(names)
    )
    disk = np.array([name.endswith("_diskio") for name in names], dtype=bool)
    need(disk.any())
    mult = np.where(disk, factor, 1.0)
    left, right = a * mult, b * mult
    flat = np.ptp(a, axis=0) == 0
    mask = ~flat & (np.ptp(b, axis=0) > 0)
    need(np.array_equal(mask, (np.ptp(left, axis=0) > 0) & (np.ptp(right, axis=0) > 0)))
    lo, center, hi = np.percentile(left, [25, 50, 75], axis=0)
    width = hi - lo
    threshold = 10 * np.finfo(float).eps
    tiny = width < threshold
    matched = width < threshold * mult
    sd = np.std(left, axis=0, ddof=0)
    invalid = tiny & (~np.isfinite(sd) | (sd <= 0))
    gap = right.max(axis=0) - center

    def indices(test):
        return [int(i) for i in (test & mask).nonzero()[0]]

    raw = np.where(tiny, 1.0, width)
    divisors = {
        "raw": raw,
        "std": np.where(tiny & ~invalid, sd, raw),
        "drop": raw,
        "denominator": np.where(tiny, mult, width),
        "both": np.where(matched, mult, width),
        "common": raw,
    }
    boards = {}
    hidden = np.zeros_like(mask)
    for method, divisor in divisors.items():
        skip = (
            tiny
            if method == "drop"
            else invalid
            if method in ("std", "common")
            else hidden
        )
        scores = gap / divisor
        need(np.isfinite(scores[mask & ~skip]).all())
        boards[method] = ranked(scores, mask & ~skip)
    return {
        "eligible": int(mask.sum()),
        "flat_before": int(flat.sum()),
        "flat_then_varies": int((flat & (np.ptp(b, axis=0) > 0)).sum()),
        "zero": indices(width == 0),
        "small": indices(tiny & (width > 0)),
        "switched": indices(tiny != matched),
        "invalid": indices(invalid),
        "boards": boards,
    }


def unpack(names, board):
    return [{"name": names[j], "score": v} for j, v in board]


def item(names, a, b, reference):
    boards = []
    scales = {}
    for arm, factor in FACTORS.items():
        summary = contrast(names, a, b, factor)
        links = {}
        for method, rows in summary.pop("boards").items():
            if rows not in boards:
                boards.append(rows)
            links[method] = boards.index(rows)
        scales[arm] = {**summary, "links": links}
    need(unpack(names, boards[scales["base"]["links"]["raw"]]) == reference)
    return {"names": names, "unique": boards, "scales": scales}


def collect(base):
    import numpy as np
    import pandas as pd
    import pyarrow as pa

    need(
        (pd.__version__, np.__version__, pa.__version__) == ("2.3.3", "2.3.5", "24.0.0")
    )
    manifest = h.get(base / "manifest.json")
    need(h.digest(dict(sorted(manifest.items()))) == q.MANIFEST)
    folder = base / "files"
    cases = windows.get_metric(
        folder,
        manifest,
        "cases.parquet",
        ["case", "dataset", "inject_time", "n_timesteps"],
    )
    keys = q.source_order(cases)
    table = cases.set_index("case")
    pages = reg.inputs()
    need(keys.keys() == pages.keys())
    out = {}
    for key, name in keys.items():
        row = table.loc[name]
        df = windows.get_metric(folder, manifest, f"{name}/metrics.parquet")
        need(df.time.is_monotonic_increasing and len(df) == row.n_timesteps)
        names, a, b = pool(df, int(row.inject_time))
        need([len(a), len(b)] == pages[key]["samples"])
        out[key] = item(names, a, b, pages[key]["metrics"])
    return {"manifest": q.MANIFEST, "input": reg.INPUT, "records": out}


def board(info, arm, method):
    j = info["scales"][arm]["links"][method]
    return unpack(info["names"], info["unique"][j])


def verified():
    obj = h.get(DOC)
    need(
        h.digest(obj) == DIGEST
        and obj["manifest"] == q.MANIFEST
        and obj["input"] == reg.INPUT
    )
    pages = reg.inputs()
    need(obj["records"].keys() == pages.keys())
    for k, r in obj["records"].items():
        need(board(r, "base", "raw") == pages[k]["metrics"])
    return obj["records"]
