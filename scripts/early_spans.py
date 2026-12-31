"""R402. Hold the scoring method fixed while moving the observation boundary."""

from scripts import source_disagreement as base

need = base.need
SECONDS = (60, 180, 600)
ARMS = ("start_old", "start_known", "end_old", "end_known", "end_p90")
US = 10**6


def aggregate(part):
    if not len(part):
        return None
    q = part.ms.quantile([0.9]).iloc[0]
    return [
        len(part),
        int(part.known.sum()),
        int(part.error.sum()),
        int(part.legacy.sum()),
        round(float(q), 2),
    ]


def change(parts, method, has_status):
    if not all(parts):
        return 0.0
    left, right = parts
    delta = right[4] / max(left[4], 0.001)
    if method == "old" and has_status:
        delta += 10 * (right[3] / right[0] - left[3] / left[0])
    if method == "known" and left[1] and right[1]:
        delta += 10 * (right[2] / right[1] - left[2] / left[1])
    return round(delta, 2)


def rank(rows, method, has_status):
    if not rows:
        return {"pick": None, "second": None, "reason": "empty", "ties": 0}
    scored = [
        (change(parts, method, has_status), name, src, parts)
        for name, src, parts in rows
    ]
    scored.sort(key=lambda x: -x[0])
    scored = scored[:20]
    out = base.summarize([(name, score) for score, name, _, _ in scored])
    _, _, source, parts = scored[0]

    def values(i):
        return [p[i] if p else None for p in parts]

    return {
        **out,
        "runner": list(scored[1][:2]) if len(scored) > 1 else None,
        "source": source,
        "requests": values(0),
        "known": values(1),
        "errors": values(2),
        "p90": values(4),
        "low": any(not p or p[0] < 10 for p in parts),
        "fallback": method == "known" and all(parts) and not all(values(1)),
    }


def boards(frame, clock, stop, names, mode):
    use = (clock >= -600 * US) & (clock < stop * US)
    x = frame.loc[use, ["serviceName", "operationName"]].copy()
    x["after"] = clock[use] >= 0
    x["ms"] = frame.loc[use, "duration"] / 1000
    code = frame.loc[use, "statusCode"]
    x["known"] = code.notna()
    x["legacy"] = (code != 0) & ~code.between(200, 399)
    x["error"] = x.known & x.legacy
    rows = []
    for (src, op), g in x.groupby(
        ["serviceName", "operationName"], sort=False, dropna=False
    ):
        name = base.rpc.tables.mapping(op, names)
        if src == "frontendservice" and "frontend" in names and src not in names:
            src = "frontend"
        parts = [aggregate(g[~g.after]), aggregate(g[g.after])]
        rows.append((name, src, parts))
    has_status = bool(x.known.any())
    return {
        arm: rank(rows, arm.split("_")[1], has_status)
        for arm in ARMS
        if arm.startswith(mode)
    }


def extract(frame, cut, services, reference=None):
    import pandas as pd

    # The trace files use integer microseconds, including sub-second boundaries.
    need(
        frame[["startTime", "duration", "operationName", "serviceName"]]
        .notna()
        .all()
        .all()
    )
    need(
        frame.startTime.between(0, 10**16).all()
        and frame.duration.between(0, 10**16).all()
    )
    need(
        all(
            pd.api.types.is_integer_dtype(frame[name])
            for name in ("startTime", "duration")
        )
    )
    frame = frame.copy(deep=False)
    frame["statusCode"] = pd.to_numeric(frame["statusCode"], errors="coerce")
    start = frame.startTime - cut * US
    end = start + frame.duration
    out = {}
    for t in SECONDS:
        trace = {
            **boards(frame, start, t, services, "start"),
            **boards(frame, end, t, services, "end"),
        }
        out[str(t)] = {
            "trace": trace,
            "spans": [
                int(((end >= -600 * US) & (end < 0)).sum()),
                int(((end >= 0) & (end < t * US)).sum()),
            ],
            "into_before": int(
                ((start < -600 * US) & (end >= -600 * US) & (end < 0)).sum()
            ),
            "into_after": int(((start < 0) & (end >= 0) & (end < t * US)).sum()),
            "unfinished": int(
                ((start >= -600 * US) & (start < t * US) & (end >= t * US)).sum()
            ),
        }
    if reference is not None:
        saved = out["600"]["trace"]["start_old"]
        need(all(saved[k] == v for k, v in reference.items()))
    return out
