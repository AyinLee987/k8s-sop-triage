"""R383. Independently replay the sealed raw rankings with scikit-learn."""

from argparse import ArgumentParser
from pathlib import Path

from scripts import queue_score, rank_units, rank_windows

q, h, need = rank_windows.q, rank_windows.h, rank_windows.need
FACTORS = {"base": 1.0, "up": 1024.0, "down": 1.0 / 1024}


def _rankings(frame, cut, samples):
    import numpy as np
    from sklearn.preprocessing import RobustScaler

    time = frame["time"]
    need(time.notna().all() and time.is_monotonic_increasing)
    names = [
        c
        for c in frame.columns
        if c not in ("time", "time.1") and not c.endswith("_latency-50")
    ]
    # R329 fills the full series before slicing, including across the boundary.
    values = frame[names].replace([np.inf, -np.inf], np.nan).ffill().fillna(0)
    left = values.loc[time < cut].tail(q.WINDOW)
    right = values.loc[time >= cut].head(q.WINDOW)
    need([len(left), len(right)] == samples and min(samples) > 0)
    keep = (left.nunique() > 1) & (right.nunique() > 1)
    columns = keep.index[keep]
    before = left[columns].to_numpy(dtype=float, copy=True)
    after = right[columns].to_numpy(dtype=float, copy=True)
    memory = columns.str.endswith("_mem")
    before[:, memory] /= 1e6
    after[:, memory] /= 1e6
    disk = columns.str.endswith("_diskio")
    need(disk.any() and len(columns) >= 20)
    for arm, factor in FACTORS.items():
        scale = np.where(disk, factor, 1.0)
        scaler = RobustScaler().fit(before * scale)
        scores = scaler.transform(after * scale).max(axis=0)
        need(np.isfinite(scores).all())
        order = np.argsort(-scores, kind="stable")[:20]
        yield (
            arm,
            [
                {
                    "name": columns[i].replace("_latency-90", "_latency"),
                    "score": round(float(scores[i]), 3),
                }
                for i in order
            ],
        )


def verify(base: Path):
    import sklearn

    if sklearn.__version__ != "1.8.0":
        raise ValueError("R383 cross-check requires scikit-learn 1.8.0")
    locked = rank_units.verified()
    samples = rank_windows.reg.inputs()
    manifest = h.get(base / "manifest.json")
    need(h.digest(dict(sorted(manifest.items()))) == q.MANIFEST)
    folder = base / "files"
    index = rank_windows.get_metric(
        folder,
        manifest,
        "cases.parquet",
        ["case", "dataset", "inject_time", "n_timesteps"],
    )
    mapping = q.source_order(index)
    need(mapping.keys() == locked.keys() == samples.keys())
    table = index.set_index("case")
    leaders = {arm: {} for arm in FACTORS}
    matched = 0
    for key, source in mapping.items():
        case = table.loc[source]
        frame = rank_windows.get_metric(folder, manifest, f"{source}/metrics.parquet")
        need(len(frame) == case.n_timesteps)
        for arm, rows in _rankings(
            frame, int(case.inject_time), samples[key]["samples"]
        ):
            reference = rank_units.board(locked[key], arm, "raw")
            for rank, (actual, expected) in enumerate(
                zip(rows, reference, strict=True), 1
            ):
                if actual != expected:
                    raise ValueError(f"R383 mismatch at {key} {arm} rank {rank}")
                matched += 1
            leaders[arm][key] = rows[0]["name"].split("_", 1)[0].replace("-db", "")

    # Only consult labels after every rank and displayed score has matched.
    cases = queue_score.verified()["score"]["cases"]
    need(cases.keys() == mapping.keys() and matched == q.N * len(FACTORS) * 20)
    return {
        "sklearn": sklearn.__version__,
        "tickets": len(cases),
        "matched_boards": sum(map(len, leaders.values())),
        "matched_ranks": matched,
        "hits": {
            arm: sum(service == cases[k]["service"] for k, service in names.items())
            for arm, names in leaders.items()
        },
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    print(h.encode(verify(parser.parse_args().base)))
