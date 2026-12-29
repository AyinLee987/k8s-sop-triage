"""Check availability at 45 s, 60 s and the final 15 s within seven R149 windows.

These are overlapping samples. Agreement does not imply an independent validation.
"""

from __future__ import annotations

from collections import Counter
from itertools import pairwise
from pathlib import Path

from scripts import catalog_live_probe as probe
from scripts import checkout_probe_replay as study
from scripts.checkout_probe_replay import SIDES, require
from scripts.harness_session import encode, get

FILE = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_PROBE_WINDOWS.json"
BOUNDARIES = {45: (0, 1), 60: (0, 2), 15: (1, 2)}


def points(extra, base):
    """Verify the three intermediate boundaries including both outer gaps."""
    require(type(extra) is dict and extra.keys() == {"stage", "pages"})
    require(type(extra["stage"]) is int and extra["stage"] == base["stage"])
    rows = extra["pages"]
    require(type(rows) is list and len(rows) == 3)
    before, after = base["before"], base["after"]
    last = study.page(before)
    published = []
    for i, item in enumerate(rows):
        require(type(item) is dict)
        if item.keys() == {"miss"}:
            require(isinstance(item["miss"], str) and item["miss"].strip())
            published.append(None)
            continue
        require(
            item.keys() == {"at", "lag", "took", "values"}
            and type(item["lag"]) in (float, int)
            and 0 <= item["lag"] <= 1
        )
        p = {k: v for k, v in item.items() if k != "lag"}
        end = study.page(p)
        require(p["took"] <= 2 and p["at"] > last and end < after["at"])
        for j, prev in enumerate(published):
            if prev is not None:
                seconds = (0, 45, 60)[i] - (0, 45, 60)[j]
                require(abs(p["at"] - prev["at"] - seconds) <= 1.05)
        published.append(p)
        last = end
    return published


def window(extra, base):
    pages = points(extra, base)
    first = base["before"]
    final = base["after"]
    ordered = [first, *[p for p in pages if p is not None], final]
    controls = {}
    for k in SIDES:

        def compare(a, b, key=k):
            return probe.compare(a["values"][key], b["values"][key])

        deltas = [compare(a, b) for a, b in pairwise(ordered)]
        outer = compare(first, final)
        require(
            outer["valid"] and all(d["valid"] or d["reason"] == "short" for d in deltas)
        )
        require(
            all(
                sum(d[metric] for d in deltas) == outer[metric]
                for metric in probe.COUNTERS
            )
        )
        controls[k] = outer["decision"]
    out = {}
    for sec, (i, j) in BOUNDARIES.items():
        start, end = pages[i], pages[j]
        if start is None or end is None:
            out[sec] = None
            continue
        detail = {}
        for k in SIDES:
            r = probe.compare(start["values"][k], end["values"][k])
            require(r["valid"] or r["reason"] == "short")
            resolved = r["valid"] and r["decision"] in ("fast", "slow")
            detail[k] = {
                "n": r["success"],
                "slow": r["slow"],
                "usable": resolved,
                "match": resolved and r["decision"] == controls[k],
            }
        out[sec] = {"duration": end["at"] - start["at"], "details": detail}
    return out


def assess(extra, data):
    study.replay(data)
    require(type(extra) is list and len(extra) == 7)
    records = [window(x, y) for x, y in zip(extra, data["windows"][6:], strict=True)]
    summary = {}
    for sec in BOUNDARIES:
        observed = [r[sec] for r in records if r[sec] is not None]
        sets = [v["details"] for v in observed]
        valid = [v for v in sets if all(p["usable"] for p in v.values())]
        series = [v[k]["n"] for v in sets for k in SIDES]
        spans = [r["duration"] for r in observed]
        summary[sec] = {
            "available": len(observed),
            "missing": len(records) - len(observed),
            "all_usable": len(valid),
            "matching": sum(all(p["match"] for p in v.values()) for v in valid),
            "skipped": len(records) - len(valid),
            "counts": dict(Counter(series)),
            "per_instance": {k: sum(v[k]["usable"] for v in sets) for k in SIDES},
            "span_s": [round(f(spans), 4) for f in (min, max)] if spans else [],
        }
    return summary


if __name__ == "__main__":
    print(encode(assess(get(FILE), get(study.SOURCE))))
