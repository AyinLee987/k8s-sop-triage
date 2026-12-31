"""R402. Compare elapsed-second metric windows against the old row-count ranking."""

from scripts import rank_units as rank
from scripts import source_disagreement as source

EMPTY = {
    "pick": None,
    "second": None,
    "best": None,
    "ties": 0,
    "reason": "empty",
    "metric": None,
}


def _summary(pool, services):
    names, before, after = pool
    boards = rank.contrast(names, before, after, rank.FACTORS["base"])["boards"]
    board = rank.unpack(names, boards["std"])
    if not board:
        return EMPTY
    rows = []
    for entry in board:
        name = source.original.read([entry])["service"]
        rows.append((name if name in services else None, entry["score"]))
    metric = board[0]["name"]
    saved = {names[i]: score for i, score in boards["raw"]}
    return {**source.summarize(rows), "metric": metric, "original": saved.get(metric)}


def _pool(window, cut, samples):
    if max(samples) <= rank.q.WINDOW:
        return rank.pool(window, cut)
    # rank.pool truncates each side to 600 rows. Dense windows must use every
    # sample, preserving its column rules, memory units and forward-only fill.
    import numpy as np

    cols = [
        c
        for c in window
        if c not in ("time", "time.1") and not c.endswith("_latency-50")
    ]
    values = window[cols].replace([np.inf, -np.inf], np.nan).ffill().fillna(0)
    data = values.to_numpy(dtype=float, copy=True)
    data[:, [c.endswith("_mem") for c in cols]] /= 1e6
    names = [c.replace("_latency-90", "_latency") for c in cols]
    return names, data[: samples[0]], data[samples[0] :]


def extract(frame, cut, services, reference):
    """Return three prefix summaries. Only the separate audit uses the full frame."""
    if not frame.time.is_monotonic_increasing or frame.time.isna().any():
        raise ValueError("metrics out of time order")
    old = rank.pool(frame, cut)
    legacy = _summary(old, services)
    if legacy != reference:
        raise ValueError("R401 metric reference mismatch")
    out = {}
    for seconds in (60, 180, 600):
        window = frame.loc[(frame.time >= cut - 600) & (frame.time < cut + seconds)]
        n = int((window.time < cut).sum())
        samples = [n, len(window) - n]
        summary = (
            _summary(_pool(window, cut, samples), services) if min(samples) else EMPTY
        )
        out[str(seconds)] = {**{k: summary[k] for k in EMPTY}, "samples": samples}
    out["600"]["legacy_samples"] = [len(old[1]), len(old[2])]
    out["600"]["legacy_changed"] = any(legacy[k] != out["600"][k] for k in EMPTY)
    return out
