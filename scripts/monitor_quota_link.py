"""R230. Evaluate the frozen local extractor against explicit, cross-line quota calculations."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from scripts import cpu_quota_claims as legacy
from scripts import monitor_first_gap as gap

need, h = gap.need, gap.h
DOC = gap.trial.ROOT / "MONITOR_QUOTA.json"
DIGEST = "bc82218264827fa1e7688d9f8ca79b13b4105c9a936a22adae91e4b91451f773"


def nominal_us(millicpu, period_ms):
    """Positive CPU limit and explicitly stated period; no measurement of real CFS usage."""
    need(
        type(millicpu) is int
        and millicpu > 0
        and type(period_ms) is int
        and 1 <= period_ms <= 1000
    )
    return max(1000, millicpu * period_ms)


def mismatch(m, period, claimed):
    need(type(claimed) in (float, int) and claimed > 0)
    return Decimal(str(claimed)) * 1000 != nominal_us(m, period)


def scope(lines, ceiling, budget, period):
    """Describe reading distance, not automatic parsing success."""
    need(1 <= ceiling <= budget <= len(lines))
    if f"{period}ms" not in lines[budget - 1].replace(" ", ""):
        return "inherited"
    if budget == ceiling:
        return "line"
    previous = max((i for i in range(1, budget) if lines[i - 1].strip()), default=0)
    return "adjacent" if previous == ceiling else "inherited"


def summarize(panel):
    totals = Counter(extracted=0, flagged=0)
    distinct = set()
    errors = {}
    locations = Counter()
    for name, record in panel.items():
        observed = set()
        for item in record["readings"]:
            svc, m, period, claim, start, line, retained, region = item
            need(
                type(retained) is bool
                and start <= line
                and region in ("line", "adjacent", "inherited")
            )
            key = (line, m, period, claim)
            need(key not in observed)
            observed.add(key)
            distinct.add((name, svc, m, period, claim))
            totals["formulas"] += 1
            locations[region] += 1
            if mismatch(m, period, claim):
                errors.setdefault(name, []).append(line)
                totals["wrong"] += 1
                totals["retained"] += int(retained)
            if key in {tuple(row) for row in record["hits"]}:
                totals["extracted"] += 1
                totals["flagged"] += int(mismatch(m, period, claim))
        totals["papers"] += 1
        totals["stated"] += int(bool(observed))
        unexpected = {tuple(r) for r in record["hits"]} - observed
        totals["outside"] += len(unexpected)
    return {
        "counts": dict(totals),
        "distinct": len(distinct),
        "errors": errors,
        "distance": dict(locations),
    }


def check(data):
    old = legacy.audit(legacy.read())
    need(old == data["legacy"])
    need(set(data["pilot"]) == set(gap.a.transfer.archive()))
    pilot = summarize(data["pilot"])
    need(set(data["counters"]) == set(pilot["errors"]) | {data["old_error"]})
    for name, meta in data["counters"].items():
        need(meta["rows"] and all(0 <= x <= y and y > 0 for _, x, y in meta["rows"]))
        need(meta["service"] in ("currencyservice", "frontend"))
        if name in pilot["errors"]:
            need(
                any(
                    row[0] == meta["service"] and mismatch(*row[1:4])
                    for row in data["pilot"][name]["readings"]
                )
            )
    return pilot


if __name__ == "__main__":
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    print(h.encode(check(data)))
