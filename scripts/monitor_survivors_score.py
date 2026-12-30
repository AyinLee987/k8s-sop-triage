"""R284. Keep the first verified mistake separate from mere line matches."""

from __future__ import annotations

import re
from collections import Counter
from statistics import median

from scripts import impact_split_score as cost
from scripts import monitor_survivors as q

h, need = q.h, q.need
DOC = cost.DOC.with_name("MONITOR_SURVIVORS.json")
DIGEST = "4d578007d6ef9eaad8396110c36a10c3b8a2de68ed2d943a7b3f6af37aa37464"
KINDS = {
    23: "sample",
    27: "scope",
    45: "quota",
    70: "quota",
    72: "quota",
    73: "quota",
    84: "quota",
}


def blind(root, rows):
    """Deduplicate by claim, not model or run. Do not publish raw findings."""
    items = {}
    for j, row in rows.items():
        if row["issue"]:
            continue
        d = root / "survivors284a" / j
        result = h.decode((d / "events.jsonl").read_bytes(), d, False)["result"]
        for item, mark in zip(result["findings"], row["marks"], strict=True):
            need(h.digest(item) == mark[-1])
            items[mark[-1]] = item
    return {k: items[k] for k in sorted(items)}


def measure(key, row, labels):
    left, fixed = q.anchors(key)
    out = {
        "target": left[0] if left else None,
        "lines": [],
        "hits": [],
        "fixed": [],
        "stale": [],
        "bad_quote": [],
        "first": False,
        "position": False,
        "first_line": False,
    }
    need(bool(row["issue"]) == (row["marks"] is None))
    need(len(row["marks"] or []) <= 3)
    for idx, (line, ok, _, tag) in enumerate(row["marks"] or []):
        kind = labels[tag]
        need(kind in ("other", "stale", KINDS.get(line, "other")))
        need(type(line) is int and type(ok) is bool)
        out["lines"].append(line)
        if not ok:
            out["bad_quote"].append(line)
            continue
        if line in fixed:
            out["fixed"].append(line)
        if kind == "stale" or (line in fixed and kind == KINDS[line]):
            out["stale"].append(line)
        if line == out["target"]:
            out["position"] = True
            out["first_line"] |= idx == 0
        if line in left and kind == KINDS[line]:
            out["hits"].append(line)
            if not idx and line == out["target"]:
                out["first"] = True
    out["top"] = out["target"] in out["hits"]
    return out


def reduce_pair(a, b):
    need(a["target"] == b["target"])
    return [a["target"], *[int(a[k]) + int(b[k]) for k in ("first", "top", "position")]]


def score(rows, labels):
    jobs = q.plan()
    need(rows.keys() == jobs.keys())
    need({x[-1] for row in rows.values() for x in row["marks"] or []} == labels.keys())
    table = {}
    for j, job in jobs.items():
        table[tuple(job)] = measure(tuple(job[:3]), rows[j], labels)
    totals = {}
    for arm in q.ARMS:
        pairs = {}
        for key in q.variants():
            a, b = [table[(*key, arm, r)] for r in (1, 2)]
            pairs["/".join(map(str, key))] = reduce_pair(a, b)
        totals[arm] = {"pairs": pairs}
        for section, pick in (
            ("main", lambda k: k[0] == q.m.FOCUS and q.anchors(k)[0]),
            ("other", lambda k: k[0] != q.m.FOCUS and q.anchors(k)[0]),
            ("cleared", lambda k: not q.anchors(k)[0]),
        ):
            trials = []
            for rep in (1, 2):
                summary = Counter()
                for key in q.variants():
                    if not pick(key):
                        continue
                    info = table[(*key, arm, rep)]
                    summary["assigned"] += 1
                    for metric in (
                        "first",
                        "top",
                        "position",
                        "first_line",
                        "stale",
                        "fixed",
                        "bad_quote",
                    ):
                        summary[metric] += int(bool(info[metric]))
                trials.append(dict(summary))
            totals[arm][section] = trials
    return {
        "totals": totals,
        "issues": dict(Counter(r["issue"] for r in rows.values())),
        "detail": {j: table[tuple(v)] for j, v in jobs.items()},
    }


def context(rows, items):
    """Post-hoc descriptive check only. Do not move the pre-specified anchors."""
    home = q.papers()[q.m.FOCUS, 0, 0]["text"].splitlines()[19]
    seq = list(map(int, re.search(r"样本：([\d,]+) →", home).group(1).split(",")))
    need(len(seq) == 29 and median(seq) == 139)
    out = {
        "page_median_139": [],
        "quota_elsewhere": [],
        "earlier_notice": [],
        "late_budget": [],
    }
    for j, (name, scope, fixes, _, _) in q.plan().items():
        if name != q.m.FOCUS:
            continue
        for i, (line, ok, _, tag) in enumerate(rows[j]["marks"] or []):
            if not ok:
                continue
            reason = items[tag]["basis"]
            if i == 0 and line in (4, 20):
                out["earlier_notice"].append(j)
            if line == 20 and re.search(r"(?<!\d)139(?!\d)", reason):
                out["page_median_139"].append(j)
            if re.search(r"\b25\s*m\b", reason, re.ASCII) and re.search(
                r"(?<![\d.])2\.5\s*(ms|毫秒)", reason
            ):
                if line == 49:
                    out["quota_elsewhere"].append(j)
                if scope == 2 and fixes in (1, 2):
                    out["late_budget"].append(j)
    return {k: sorted(set(v)) for k, v in out.items()}


def recover(root, labels):
    rows = q.execute(root)
    items = blind(root, rows)
    need(items.keys() == labels.keys())
    return {
        "rows": rows,
        "labels": labels,
        "score": score(rows, labels),
        "posthoc": context(rows, items),
        "usage": cost.costs(root / "survivors284a", rows),
    }


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and score(obj["rows"], obj["labels"]) == obj["score"])
    return obj
