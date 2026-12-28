"""Release integral CFS counts and bracket timestamps from the disposable probe."""

import itertools
import re

from experiments.business.cfs_probe_pod import CASES, NAMES
from scripts.cfs_crossread import check_member

Q = {"scope": "self", "quota_us": [5000, 100000]}


def table_rows(table):
    out = {}
    for line in table.splitlines()[2 : 2 + len(CASES)]:
        parts = [x.strip() for x in line.split("|")]
        name = parts[1]
        if name not in CASES or name in out:
            raise ValueError("unexpected aggregate")
        cell = parts[5]
        m = re.fullmatch(r"(\d+)%（(\d+)/(\d+)）", cell)
        if m:
            percentage, n, d = map(int, m.groups())
            if not 0 <= n <= d or not d or round(100 * n / d) != percentage:
                raise ValueError("aggregate counts")
            out[name] = [n, d]
        elif cell == "-":
            out[name] = None
        else:
            raise ValueError("aggregate format")
    if out.keys() != CASES.keys():
        raise ValueError("missing pod")
    return out


def reverse_steps(seq):
    return [b[0] - a[0] for a, b in itertools.pairwise(seq) if b[0] < a[0]]


def redact(raw):
    """Keep process order, removing wall-clock dates and unrelated resource data."""
    floor = min(log[1][0] for pod in raw["logs"].values() for log in pod.values())

    def relative(point):
        t, h, p = point
        if not all(type(v) is int for v in point):
            raise ValueError("bad point")
        return [t - floor, h, p]

    data = {"pause_ms": raw["pause_ms"], "table": table_rows(raw["table"]), "pods": {}}
    for name in CASES:
        members = {}
        for key in NAMES:
            row = raw["view"][name]["members"][key]
            logs = raw["logs"][name][key]
            if logs[0] != Q or row["status"] != "ok":
                raise ValueError("incompatible source")
            members[key] = {
                "quota_us": Q["quota_us"],
                "first": relative(row["first"]),
                "last": relative(row["last"]),
                "counts": row["counts"],
                "process": [relative(t) for t in logs[1:]],
            }
        data["pods"][name] = members
    return data


def assess(data):
    def point(sample):
        t, n, p = sample
        if (
            not all(type(x) is int for x in sample)
            or not 0 <= n <= p
            or not 0 <= t <= 180000
        ):
            raise ValueError("malformed point")
        return [1700000000000 + t, n, p]

    def analyze(item):
        first, last = point(item["first"]), point(item["last"])
        n, p = last[1] - first[1], last[2] - first[2]
        if (
            item["quota_us"] != Q["quota_us"]
            or not first[0] < last[0]
            or not 0 <= n <= p
            or [n, p] != item["counts"]
        ):
            raise ValueError("inconsistent CFS evidence")
        trace = [point(x) for x in item["process"]]
        if len(trace) < 2:
            raise ValueError("missing trace")
        status = check_member(
            {"status": "ok", "first": first, "last": last, "counts": [n, p]}, trace
        )
        return {
            "state": status["state"],
            "reason": status["reason"],
            "counts": [n, p],
            "ms": last[0] - first[0],
            "steps_ms": reverse_steps(trace),
            "samples": len(trace),
            "counter_drops": sum(
                y[1] < x[1] or y[2] < x[2] for x, y in itertools.pairwise(trace)
            ),
        }

    if (
        data["pods"].keys() != CASES.keys()
        or data["table"].keys() != CASES.keys()
        or data["pause_ms"] < 30000
    ):
        raise ValueError("incomplete cohort")
    results = {}
    for k, flags in CASES.items():
        pod = data["pods"][k]
        if set(pod) != set(NAMES):
            raise ValueError("wrong members")
        cases = [analyze(pod[x]) for x in NAMES]
        visible = data["table"][k]
        counts = [a["counts"] for a in cases]
        direct = [sum(v) for v in zip(*counts, strict=True)]
        swapped = [sum(v) for v in zip(*reversed(counts), strict=True)]
        if direct != visible or direct != swapped or not direct[1]:
            raise ValueError("aggregate mismatch")
        windows = {tuple(pod[x][y][0] for y in ("first", "last")) for x in NAMES}
        states = [x["state"] for x in cases]
        results[k] = {
            "members": cases,
            "same_window": len(windows) == 1,
            "pct": 100 * direct[0] / direct[1],
            "match": None
            if "unknown" in states
            else states == ["high" if busy else "low" for busy in flags],
        }
    a, b = (results[k] for k in ("app-only", "aux-only"))
    gap = abs(a["pct"] - b["pct"])
    return {
        "pods": results,
        "gap_pp": gap,
        "supported": bool(gap <= 10 and a["match"] and b["match"]),
    }


if __name__ == "__main__":
    import json
    from pathlib import Path

    print(
        json.dumps(
            assess(
                json.loads(
                    (
                        Path(__file__).resolve().parents[1] / "docs" / "CFS_LIVE.json"
                    ).read_text("utf8")
                )
            ),
            indent=2,
        )
    )
