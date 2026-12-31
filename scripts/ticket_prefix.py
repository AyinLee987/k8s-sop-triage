"""R405. Keep the order of R386 and take its disjoint remainder, before labels."""

import hashlib
from io import BytesIO

from scripts import early_metrics
from scripts import rank_units as rank
from scripts import ticket_transfer as tt

h, need = tt.h, tt.need
DOC = tt.DOC.with_name("TICKET_PREFIX.json")
DIGEST = "5f2a157a853ac6cb664837a407fec50f81e35fb5373b0ad26ff5c2f712b818a7"
WINDOW = 60
METER = 256 * 2**20
TRACE = 2048 * 2**20


def order(raw):
    pilot = tt.select(list(raw))
    need(h.digest(pilot) == tt.verified()["order"])
    ordered = sorted(
        raw, key=lambda k: hashlib.sha256(("tt386/" + k).encode()).digest()
    )
    need(ordered[:12] == list(pilot.values()))
    rest = {f"t{i:03d}": k for i, k in enumerate(ordered[12:], 13)}
    need(len(rest) == 78 and not set(rest.values()) & set(pilot.values()))
    return rest


def load_index(reader, fields):
    import pandas as pd

    table = pd.read_parquet(
        BytesIO(reader.parquet("cases.parquet")), columns=["case", "dataset", *fields]
    )
    frame = table.loc[table.dataset == "RE2-TT"].set_index("case")
    return order(list(frame.index)), frame


def metric_page(frame, cut):
    import numpy as np

    need(frame.time.notna().all() and frame.time.is_monotonic_increasing)
    need(
        all(
            name in ("time", "time.1") or tt.METRIC.fullmatch(name)
            for name in frame.columns
        )
    )
    x = frame.loc[(frame.time >= cut - 600) & (frame.time < cut + WINDOW)]
    pre = int((x.time < cut).sum())
    sizes = [pre, len(x) - pre]
    board = []
    small = []
    if min(sizes) > 0:
        names, a, b = early_metrics._pool(x, cut, sizes)
        old = rank.contrast(names, a, b, 1.0)
        board = [[names[i], score] for i, score in old["boards"]["std"]]
        small = sorted(names[i] for i in old["small"] + old["zero"])
        need(all(np.isfinite(s) for _, s in board))
    reasons = []
    if min(sizes) < 30:
        reasons.append("samples")
    if len(board) < 20:
        reasons.append("metrics")
    return {
        "samples": sizes,
        "metrics": board,
        "tiny": small,
        "eligible": not reasons,
        "reasons": reasons,
    }


def collect(progress=None):
    import numpy as np
    import pandas as pd
    import pyarrow as pa

    need(
        (pd.__version__, np.__version__, pa.__version__) == ("2.3.3", "2.3.5", "24.0.0")
    )
    reader = tt.Reader()
    reader.remaining = METER - (tt.CAP - reader.remaining)
    keys, meta = load_index(reader, ["n_timesteps", "inject_time"])
    pages = {}
    pool = set()
    for k, name in keys.items():
        df = pd.read_parquet(BytesIO(reader.parquet(name + "/metrics.parquet")))
        need(len(df) == meta.at[name, "n_timesteps"])
        pool.update(tt.q.candidates(df.columns))
        pages[k] = metric_page(df, int(meta.at[name, "inject_time"]))
        del df
        if progress:
            progress(k)
    need(all(tt.SERVICE.fullmatch(name) for name in pool))
    old = set(tt.verified()["pages"]["t001"]["services"])
    return {
        "source": tt.DIGEST,
        "order": h.digest(keys),
        "services": sorted(pool),
        "added": sorted(pool - old),
        "absent": sorted(old - pool),
        "pages": pages,
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["source"] == tt.DIGEST)
    need(set(data["pages"]) == {f"t{i:03d}" for i in range(13, 91)})
    names = set(data["services"])
    need(sorted(names) == data["services"])
    old = set(tt.verified()["pages"]["t001"]["services"])
    need(data["added"] == sorted(names - old) and data["absent"] == sorted(old - names))
    for p in data["pages"].values():
        need(
            p["eligible"]
            == (min(p["samples"]) >= 30 and len(p["metrics"]) == 20)
            == (not p["reasons"])
        )
        need(all(k.split("_")[0].replace("-db", "") in names for k, _ in p["metrics"]))
    return data


if __name__ == "__main__":
    verified()
    need(h.digest(collect(print)) == DIGEST)
