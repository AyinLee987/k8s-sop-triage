"""Count overlapping evidence and independent ready incidents for R331."""

from itertools import combinations


def _validate(row):
    keys = {"group", "incident", "window", "obs", "ready"}
    if not isinstance(row, dict) or not keys.issubset(row):
        raise ValueError("incomplete incident row")
    if not isinstance(row["incident"], str) or not row["incident"].strip():
        raise ValueError("expected a nonempty incident identifier")
    if not isinstance(row["ready"], bool):
        raise TypeError("expected a boolean ready flag")
    window, obs = row["window"], row["obs"]
    if window is not None and (
        not isinstance(window, list)
        or len(window) != 2
        or any(type(value) is not int for value in window)
        or window[0] > window[1]
    ):
        raise ValueError("expected an ordered pair of microsecond timestamps")
    if obs is not None and not isinstance(obs, str):
        raise ValueError("expected a string observation fingerprint")
    if row["ready"] and (window is None or not (obs or "").strip()):
        raise ValueError("a ready incident requires a window and a fingerprint")


def _counts(rows):
    ready = [i for i, row in enumerate(rows) if row["ready"]]
    conflicts = set()
    overlap_pairs = incident_pairs = obs_pairs = 0
    for i, j in combinations(range(len(rows)), 2):
        a, b = rows[i], rows[j]
        x, y = a["window"], b["window"]
        overlap = x is not None and y is not None and x[0] <= y[1] and y[0] <= x[1]
        same_incident = a["incident"] == b["incident"]
        same_obs = bool((a["obs"] or "").strip()) and a["obs"] == b["obs"]
        overlap_pairs += overlap
        incident_pairs += same_incident
        obs_pairs += same_obs
        if overlap or same_incident or same_obs:
            conflicts.add((i, j))

    # At most 2**12 subsets. A chain of overlaps can have disjoint endpoints.
    independent = next(
        size
        for size in range(len(ready), -1, -1)
        if any(
            conflicts.isdisjoint(combinations(group, 2))
            for group in combinations(ready, size)
        )
    )
    return {
        "n": len(rows),
        "ready": len(ready),
        "overlap_pairs": overlap_pairs,
        "incident_pairs": incident_pairs,
        "obs_pairs": obs_pairs,
        "independent": independent,
    }


def summary(rows):
    """Count pairs across all records and maximize independence only among ready rows."""
    if len(rows) != 12:
        raise ValueError("expected 12 records")
    for row in rows:
        _validate(row)
    redis = [row for row in rows if row["group"] == "redis"]
    other = [row for row in rows if row["group"] == "other"]
    if len(redis) != 4 or len(other) != 8:
        raise ValueError("expected 4 redis and 8 other records")
    result = {"all": _counts(rows), "redis": _counts(redis), "other": _counts(other)}
    result["advance"] = (
        result["all"]["ready"] >= 8 and result["redis"]["independent"] >= 2
    )
    return result
