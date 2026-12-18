"""Contrast a first-list, number-only baseline with two explicit payment checks.

Only synthetic data. The detector is never given labels. Reuse this scorer
on new, separately frozen files. Do not use the numeric baseline in production.
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path
from statistics import median

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).resolve().parents[1])]
import drift_median_cases as suite

from triage import decision_sample, payment_sample
from triage.redecision import require


def numeric(message):
    report = json.loads(message["content"])
    root = report["root_causes"][0]
    # Assume one count followed by durations, and the first number after
    # "median". Deliberately do not align the units, endpoints or scope.
    for text in root["evidence"]:
        values = list(map(int, re.findall("[0-9]+", text)))
        if len(values) < 4 or values[0] != len(values) - 1:
            continue
        actual = median(values[1:])
        for field in ("cause", "explains"):
            if m := re.search(r"中位[^0-9]{0,12}([0-9]+)", root.get(field, "")):
                if int(m[1]) != actual:
                    return {"field": "root_causes.0." + field, "median_ms": actual}
                return None
        return None
    return None


def compare(cases):
    methods = {"sentence": decision_sample.check, "numeric": numeric, "bound": payment_sample.check}
    scores = {key: Counter() for key in methods}
    by_source = {}
    rows = {}
    for row in cases:
        key = row["id"]
        require(key not in rows)
        msg = {"role": "assistant", "content": json.dumps(row["report"], ensure_ascii=False)}
        results = {}
        for label, check in methods.items():
            results[label] = outcome = suite._score(row, check(msg))
            scores[label][outcome] += 1
        rows[key] = results
        by_source.setdefault(key[0], Counter())[results["bound"]] += 1
    require(rows)
    return {"scores": scores, "bound_by_source": by_source, "results": rows}


if __name__ == "__main__":
    print(json.dumps(compare(suite.cases()), sort_keys=True, allow_nan=False))
