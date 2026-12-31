"""R382. Negative time controls using the exact metric files of R329."""

import hashlib
from io import BytesIO

from scripts import queue_sessions as reg

h, q, need = reg.h, reg.source, reg.need
DOC = reg.DOC / "RANK_WINDOWS.json"
DIGEST = "51eaa46d2dce425c27e5872449216e01c9ff3303f3f0c058ec4de0b854ea0282"
WINDOWS = {
    "before": (-600, -300, 0),
    "after": (-300, 0, 300),
    "control": (-600, -450, -300),
    "short": (-150, 0, 150),
    "original": (-600, 0, 600),
}


def get_metric(folder, manifest, name, columns=None):
    import pandas as pd

    size, digest = manifest[name]
    data = (folder / name).read_bytes()
    need(len(data) == size and hashlib.sha256(data).hexdigest() == digest)
    return pd.read_parquet(BytesIO(data), columns=columns)


def compare(left, right, expected, original=None):
    import numpy as np
    import pandas as pd

    # The reference ranking carries values forward. For new contrasts we seal
    # each half independently, so nothing crosses the artificial boundary.
    n, m = len(left), len(right)
    pair = pd.concat([left, right], ignore_index=True)
    gaps = np.diff(pair.time.to_numpy())
    info = {
        "sizes": [n, m],
        "span": int(pair.time.iloc[-1] - pair.time.iloc[0]) if len(pair) > 1 else 0,
        "irregular": int((gaps != 1).sum()),
    }

    def fail(reason):
        return {**info, "reason": reason}

    if n != expected or m != expected:
        return fail("short")
    if (gaps <= 0).any():
        return fail("order")
    if original is None:

        def own(frame):
            return frame.replace([np.inf, -np.inf], np.nan).ffill().fillna(0)

        work = pd.concat([own(left), own(right)], ignore_index=True)
        ranked, sizes = q.ranking(work, right.time.iloc[0])
        need(sizes == [n, m])
    else:
        ranked = original
    if not ranked or ranked[0]["score"] <= 0:
        return fail("nonpositive")
    name = ranked[0]["name"]
    score = ranked[0]["score"]
    info.update(metric=name, score=score)
    if len(ranked) > 1 and ranked[1]["score"] == score:
        return fail("tie")
    columns = [k for k in pair.columns if k.replace("_latency-90", "_latency") == name]
    if len(columns) != 1:
        return fail("unclear")
    values = pair[columns[0]].to_numpy()
    if not np.isfinite(values).all():
        return fail("missing")
    return {**info, "reason": None}


def inspect(frame, split, expected):
    need(frame.time.notna().all() and frame.time.is_monotonic_increasing)
    ranked, sizes = q.ranking(frame, split)
    need(ranked == expected["metrics"] and sizes == expected["samples"])
    at = int((frame.time < split).sum())

    def take(a, b):
        return frame.iloc[max(0, at + a) : max(at + b, 0)]

    out = {}
    for arm, (a, b, c) in WINDOWS.items():
        out[arm] = compare(
            take(a, b), take(b, c), c - b, ranked if arm == "original" else None
        )
    return out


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
    cases = get_metric(
        folder,
        manifest,
        "cases.parquet",
        ["case", "dataset", "inject_time", "n_timesteps"],
    )
    keys = q.source_order(cases)
    table = cases.set_index("case")
    pages = reg.inputs()
    need(pages.keys() == keys.keys())
    windows = {}
    for public, source in keys.items():
        row = table.loc[source]
        frame = get_metric(folder, manifest, f"{source}/metrics.parquet")
        need(len(frame) == row.n_timesteps)
        windows[public] = inspect(
            frame, int(row.inject_time), reg.public(pages[public])
        )
    return {"source": reg.INPUT, "manifest": q.MANIFEST, "windows": windows}


def verified():
    data = h.get(DOC)
    need(
        h.digest(data) == DIGEST
        and data["source"] == reg.INPUT
        and data["manifest"] == q.MANIFEST
    )
    need(data["windows"].keys() == reg.inputs().keys())
    return data["windows"]
