"""Conditional timing ambiguity on a verified exact checkout log retry.

Pair every visible start with one later paid marker on the same page, solely
as a sensitivity check. A filtered or incomplete page need not be closed in
reality. No request identities, cross-page matches or service latency claims.
"""

from __future__ import annotations

from itertools import pairwise

from triage import (
    checkout_markers,
    holmes_io,
    log_claim_evidence,
    log_pages,
    trajectory,
)
from triage.log_preview import split_output

_MAX_LINES = 256
_MAX_MATCHES = 256


def _pairings(labels):
    """Enumerate *all* assignments or abstain. A paid marker consumes one open start."""
    if not labels or len(labels) > _MAX_LINES or any(type(v) is not int or v not in (0, 1) for v in labels):
        return []
    if labels.count(0) != labels.count(1):
        return []
    paths = [((), ())]
    for i, marker in enumerate(labels, 1):
        if marker == 0:
            paths = [(starts + (i,), pairs) for starts, pairs in paths]
            continue
        count = len(paths[0][0])
        if not count or count * len(paths) > _MAX_MATCHES:
            return []
        paths = [
            (starts[:k] + starts[k + 1 :], pairs + ((start, i),))
            for starts, pairs in paths
            for k, start in enumerate(starts)
        ]
    return [pairs for _, pairs in paths]


def _measure(stamps, labels):
    if (
        len(labels) != len(stamps)
        or any(type(v) is not int for v in stamps)
        or any(a >= b for a, b in pairwise(stamps))
    ):
        return None
    candidates = _pairings(labels)
    if not candidates:
        return None
    common = set(candidates[0])
    twice = []
    for pairs in candidates:
        common.intersection_update(pairs)
        gaps = sorted(stamps[y - 1] - stamps[x - 1] for x, y in pairs)
        twice.append(gaps[(len(gaps) - 1) // 2] + gaps[len(gaps) // 2])
    certain = {i for pair in common for i in pair}
    return {
        "matchings": len(candidates),
        "pairs_per_matching": len(candidates[0]),
        "shared_pairs": len(common),
        "variable_lines": [i for i in range(1, len(labels) + 1) if i not in certain],
        "min_twice_median_ns": min(twice),
        "max_twice_median_ns": max(twice),
    }


def _read(raw, entry):
    event, params, counts = entry
    content = raw["tool_calls"][event["call"] - 1]["result"]["data"]
    body, footer = split_output(content.replace("\r\n", "\n").lstrip("\n"))
    if not body or not footer or len(body) > 1_000_000:
        return None
    try:
        result = checkout_markers._read(body, params["pod_name"])
    except (ValueError, RecursionError, OverflowError):
        return None
    if not result:
        return None
    stamps, labels = result
    if not stamps or len(stamps) != counts[1] or not log_pages.times_fit(params, footer, stamps[0], stamps[-1]):
        return None
    return stamps, labels


def _compare(raw, pages, source, target):
    call = target["call"]
    _, params, counts = pages[call]
    result = {
        "failure": source["call"],
        "call": call,
        "visible_from": target["visible_from"],
        "shown": counts[1],
        "available": counts[2],
        "omitted": counts[3],
        "filtered": any(
            isinstance(params.get(k), str) and bool(params[k].strip()) for k in ("filter", "exclude_filter")
        ),
        "rpc_linked": False,
        "timing": None,
        "same_prior_markers": None,
    }
    current = _read(raw, pages[call])
    if current is None:
        return result
    stamps, labels = current
    result["timing"] = _measure(stamps, labels)
    if result["timing"] is None:
        return result
    prior = set()
    for page in source["pages"]:
        if not page["same_pod"] or page["phase"] != "prior":
            continue
        previous = _read(raw, pages[page["call"]])
        if previous is None:
            return result
        prior.update(zip(*previous, strict=True))
    result["same_prior_markers"] = sum(item in prior for item in zip(stamps, labels, strict=True))
    return result


def inspect(raw):
    """Include only verified, later, same-Pod responses to the exact quoted request."""
    view = log_claim_evidence.audit(raw)
    targets = [
        (r, p)
        for r in view["rows"]
        if r["service"] == "checkoutservice"
        for p in r["pages"]
        if p["phase"] == "later" and p["same_pod"] and p["exact"]
    ]
    if not targets:
        return []
    trace = trajectory.review(raw)
    requests, replies = holmes_io.completed_tools(holmes_io.evidence_history(raw))
    pages = {
        entry[0]["call"]: entry
        for entry in log_claim_evidence._pages(raw, trace, {"checkoutservice"}, requests, replies)
    }
    return [_compare(raw, pages, source, page) for source, page in targets]
