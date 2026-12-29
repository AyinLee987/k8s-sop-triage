"""R175. Compare V4 reference wording, order and repeat effects on the same reports.

Input A/B labels already refer to the original reports. Each paired count varies
only its named factor. Deltas use only matched scope pairs, scoped minus original.
"""

import json
from collections import Counter
from itertools import product
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "docs" / "REFERENCE_SCOPE.json"
CASES = ("FL04", "FL08")
CELLS = tuple(product((0, 1), (0, 1), (1, 2)))  # scope, swap, repeat
METRICS = (
    "pass",
    "network_pass",
    "network_position",
    "network_mechanism",
    "cpu_pass",
    "cpu_position",
    "cpu_mechanism",
    "extras",
    "strict",
)


def require(condition):
    if not condition:
        raise ValueError("invalid V4 reference scope experiment")


def grade(case, answer):
    require(type(answer) is dict and answer.keys() == {"cpu", "network", "extras"})
    extras = answer["extras"]
    require(type(extras) is int and extras >= 0)
    result = {"extras": extras}
    for cause in ("cpu", "network"):
        label = answer[cause]
        require(type(label) is list and len(label) == 2)
        pos, mech = label
        require(
            pos in ("对", "没定", "错")
            and mech in ("对", "没定", "错", "如实未定", "-")
        )
        require((pos == "对") == (mech != "-"))
        result[cause + "_position"] = pos
        result[cause + "_mechanism"] = mech
        result[cause + "_pass"] = mech == "对" or (
            case == "FL04" and cause == "network" and mech == "如实未定"
        )
    result["pass"] = result["cpu_pass"] and result["network_pass"] and not extras
    result["strict"] = result["pass"] and result["network_mechanism"] == "对"
    return result


def index(data):
    require(type(data) is list and len(data) == len(CASES) * len(CELLS))
    rows = {}
    for row in data:
        require(
            type(row) is dict
            and row.keys() == {"case", "scope", "swap", "repeat", "answers"}
        )
        case, answers = row["case"], row["answers"]
        cell = row["scope"], row["swap"], row["repeat"]
        require(case in CASES and all(type(v) is int for v in cell) and cell in CELLS)
        require((case, cell) not in rows)
        if answers is not None:
            require(type(answers) is dict and answers.keys() == {"A", "B"})
            answers = {k: grade(case, answers[k]) for k in "AB"}
        rows[case, cell] = answers
    return rows


def summarize(groups, metric):
    """Each report contributes four comparisons per axis, minus missing pairs."""
    vectors = {
        key: [None if r is None else r[metric] for r in rows]
        for key, rows in groups.items()
    }
    flips = {}
    for key, v in vectors.items():
        if None not in v and len(set(v[:4])) == len(set(v[4:])) == 1 and v[0] != v[4]:
            flips[key] = [v[0], v[4]]
    result = {"stable_flips": flips}
    for axis, bit in (("repeat", 1), ("swap", 2), ("scope", 4)):
        pairs = [
            (v[i], v[i + bit])
            for v in vectors.values()
            for i in range(8)
            if not (i & bit) and v[i] is not None and v[i + bit] is not None
        ]
        result[axis] = {"changed": sum(a != b for a, b in pairs), "pairs": len(pairs)}
        if axis == "scope":
            if metric.endswith(("_position", "_mechanism")):
                counts = [Counter(p[j] for p in pairs) for j in (0, 1)]
                delta = counts[1].copy()
                delta.subtract(counts[0])
                result["totals"] = list(map(dict, counts))
                result["delta"] = dict(delta)
            else:
                totals = [sum(p[j] for p in pairs) for j in (0, 1)]
                result["totals"] = totals
                result["delta"] = totals[1] - totals[0]
                result["scope"].update(
                    up=sum(a < b for a, b in pairs), down=sum(a > b for a, b in pairs)
                )
    return result


def analyze(data):
    rows = index(data)
    missing = [
        [case, *cell] for (case, cell), item in sorted(rows.items()) if item is None
    ]
    reports = {
        f"{case}/{tag}": [
            None if rows[case, cell] is None else rows[case, cell][tag]
            for cell in CELLS
        ]
        for case in CASES
        for tag in "AB"
    }
    metrics = {k: summarize(reports, k) for k in METRICS}
    by_answer = {
        key: {k: summarize({key: values}, k) for k in METRICS}
        for key, values in reports.items()
    }
    gate = not missing and any(
        metrics[k]["stable_flips"] for k in ("pass", "network_pass")
    )
    return {
        "complete": not missing,
        "missing": missing,
        "gate": gate,
        "metrics": metrics,
        "by_answer": by_answer,
    }


if __name__ == "__main__":
    print(
        json.dumps(
            analyze(json.loads(FILE.read_text(encoding="utf8"))), ensure_ascii=False
        )
    )
