"""R184 exploratory supplement. Correlate warning codes with the paired page times."""

from __future__ import annotations

from itertools import groupby
from pathlib import Path

from scripts import ads_replay as study

h, require = study.h, study.require
FILE = Path(__file__).resolve().parents[1] / "docs/ADS_WARNINGS.json"
CODES = ("DeadlineExceeded", "Unavailable", "other", "none")


def compact(codes):
    return [[code, sum(1 for _ in group)] for code, group in groupby(codes)]


def segments(record, labels, side):
    require(
        side in ("A", "B") and type(labels) is list and 1 <= len(labels) <= study.SPAN
    )
    i = int(side == "B")
    rows = record["pairs"]
    start = 0
    previous = None
    result = []
    for segment in labels:
        require(type(segment) is list and len(segment) == 2)
        code, n = segment
        require(
            code in CODES
            and code != previous
            and type(n) is int
            and 1 <= n <= study.SPAN - start
        )
        previous = code
        pairs = rows[start : start + n]
        require(all(pair[i][6] == (code != "none") for pair in pairs))
        result.append(
            {
                "first": start + 1,
                "count": n,
                "code": code,
                "target_minus_control_ms": study.route(pairs, record["target"])[
                    "frontend_paired_ms"
                ],
            }
        )
        start += n
    require(start == study.SPAN)
    return result


def summarize(data, codes):
    require(study.replay(data)["valid"])
    require(type(codes) is list and len(codes) == 2)
    out = []
    for r, label in zip(data, codes, strict=True):
        require(type(label) is dict and label.keys() == {"A", "B"})
        offset = r["clock"]["before"]
        result = {key: segments(r, label[key], key) for key in ("A", "B")}
        result["target"] = r["target"]
        # Pool both pages here only to describe the ordered transition.
        result["first25"] = study.route(r["pairs"][offset : offset + 25], r["target"])
        out.append(result)
    return out


if __name__ == "__main__":
    print(h.encode(summarize(h.get(study.FILE), h.get(FILE))))
