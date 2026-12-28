"""Replay clean RPC histogram increments without treating them as live OBI measurements."""

import json
from collections import Counter, defaultdict

from scripts import catalog_boundary as capture
from triage.histogram_counts import at_least

MS = capture.MS
THRESHOLD = 180 * MS
CURRENT = (100, 250)
DEFAULT = (0, 5, 10, 25, 50, 75, 100, 250, 500, 750, 1000, 2500, 5000, 7500, 10000)
FINE = (5, *CURRENT)
EXTRA = (100, 180, 250)


def groups():
    data = capture.read(capture.LEDGER)
    capture.evaluate(data)
    result = defaultdict(list)
    for group in data["groups"]:
        counts = capture.verify(group, group["mode"])
        for row in group["rows"]:
            if not row["group"] or row["method"] == "Check":
                continue
            server = capture.paired(row, counts)
            capture.require(server is not None)
            for side, value in (("client", row["elapsed"]), ("server", server)):
                result[(group["mode"], row["method"], side)].append(value)
    capture.require(
        len(result) == 24 and all(len(values) == 6 for values in result.values())
    )
    return result


def project(values, edges, slack_ms):
    buckets = {edge * MS: sum(t <= edge * MS for t in values) for edge in edges}
    bounds = None
    if slack_ms is not None:
        total = sum(values)
        bounds = max(0, total - slack_ms * MS), total + slack_ms * MS
    return at_least(len(values), buckets, THRESHOLD, sum_range=bounds)


def assess(cases, edges, slack):
    scores = Counter()
    details = {}
    for key, values in cases.items():
        n = len(values)
        lo, hi = project(values, edges, slack)
        actual = sum(t >= THRESHOLD for t in values)
        capture.require(0 <= lo <= actual <= hi <= n)
        scores["groups"] += 1
        scores["width"] += hi - lo
        scores["exact"] += hi == lo
        scores["any_yes"] += lo > 0
        scores["any_no"] += hi == 0
        scores["most_yes"] += 2 * lo > n
        scores["most_no"] += 2 * hi <= n
        details["/".join(key)] = [lo, hi, actual]
    return {"score": scores, "ranges": details}


def run():
    source = groups()
    pooled = defaultdict(list)
    for (_, method, side), values in source.items():
        pooled[(method, side)].extend(values)
    settings = {"current": CURRENT, "five": FINE, "default": DEFAULT, "extra": EXTRA}
    return {
        scope: {
            name + ("" if slack is None else f"+sum{slack}"): assess(
                cases, edges, slack
            )
            for name, edges in settings.items()
            for slack in ([None] if name == "extra" else [None, 0, 1, 10])
        }
        for scope, cases in (("separate", source), ("pooled", pooled))
    }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
