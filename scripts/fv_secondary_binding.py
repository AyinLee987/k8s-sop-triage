"""Bind an archived grade to its original numbered roots, independently of edits.

The output contains only structural references, never the archived prose. A
projected success is conditional on the original grade, not a new assessment.
"""

from __future__ import annotations

import re


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _target_matches(obj, target):
    # Do not treat an arbitrary hyphenated service as a Pod of its prefix.
    # A controller-generated Pod name ends in a revision hash and a short id.
    parts = obj.split("/")
    name = parts[-1]
    if not target:
        return False
    if obj == target or name == target:
        return True
    return (
        len(parts) >= 2
        and parts[-2].lower() == "pod"
        and re.fullmatch(re.escape(target) + r"-[a-z0-9]{8,10}-[a-z0-9]{5}", name)
        is not None
    )


def _contains(value, quote):
    if isinstance(value, str):
        return quote in value
    if isinstance(value, dict):
        value = value.values()
    elif not isinstance(value, list):
        return False
    return any(_contains(child, quote) for child in value)


def _anchor(roots, rating):
    """Require an exact excerpt in one substantive field of just one root."""
    target = rating.get("target")
    quote = rating.get("quote")
    named = [
        i
        for i, root in roots.items()
        if isinstance(target, str) and _target_matches(root["object"], target)
    ]
    hits = []
    if (
        isinstance(quote, str)
        and quote.strip()
        and quote.strip() not in (target, "未提及")
    ):
        hits = [
            i
            for i, root in roots.items()
            if any(
                _contains(root.get(key), quote)
                for key in ("cause", "explains", "evidence")
            )
        ]
    # A repeated excerpt is ambiguous even when only one object's name matches.
    # A missing excerpt cannot be repaired from a matching service name alone.
    matched = len(hits) == 1 and hits[0] in named
    candidates = [i for i in named if i in hits] or named
    return {
        "item": hits[0] if matched else None,
        "candidates": candidates,
        "hits": hits,
    }


def bind(report, g):
    """Map secondary indices to True (extra), False (located cause) or None.

    The mechanism decision remains the grader's. A located cause is protected
    even if its mechanism was uncertain or wrong. All roots, including primary
    roots, participate in the uniqueness and conflict checks.
    """
    raw = report.get("root_causes")
    _require(isinstance(raw, list) and raw, "expected a root list")
    roots = {str(i): row for i, row in enumerate(raw, 1)}
    for row in raw:
        _require(
            isinstance(row, dict)
            and row.get("role") in ("primary", "secondary")
            and isinstance(row.get("object"), str)
            and row["object"].strip(),
            "invalid root",
        )
    causes, extras = g.get("causes"), g.get("extras")
    _require(
        isinstance(causes, list)
        and causes
        and isinstance(extras, list)
        and all(isinstance(row, dict) for row in causes + extras),
        "invalid archived grade",
    )
    for cause in causes:
        _require(
            type(cause.get("ok")) is bool
            and cause.get("position") in ("对", "错", "没定")
            and (not cause["ok"] or cause["position"] == "对"),
            "inconsistent archived position",
        )
    causes_ok = all(c["ok"] for c in causes)
    _require(
        g.get("success") is (causes_ok and not extras), "inconsistent archived verdict"
    )

    causes_bound = [_anchor(roots, c) for c in causes]
    extras_bound = [_anchor(roots, e) for e in extras]
    claims = {i: [] for i in roots}
    for entry, anchor in zip(causes, causes_bound, strict=True):
        located = entry["position"] == "对"
        for i in anchor["candidates"]:
            claims[i].append(False if located and anchor["item"] == i else None)
    for anchor in extras_bound:
        for i in anchor["candidates"]:
            claims[i].append(True if anchor["item"] == i else None)

    labels = {
        i: claims[i][0] if len(claims[i]) == 1 else None
        for i, root in roots.items()
        if root["role"] == "secondary"
    }
    return {
        "labels": labels,
        "success": g["success"],
        "causes_ok": causes_ok,
        "causes": causes_bound,
        "extras": extras_bound,
    }


def project(binding, moves):
    """Return [lower, upper] for the retained-list pass indicator.

    Invalid or omitted decisions retain the old item. Unknown mappings cannot
    produce a confirmed gain. The upper bound allows a possible removal only
    for an extra with a candidate among the slots actually moved.
    """
    labels = binding["labels"]
    _require(
        isinstance(moves, dict)
        and moves.keys() <= labels.keys()
        and all(type(v) is bool or v is None for v in moves.values()),
        "invalid secondary moves",
    )
    moved = {i for i, move in moves.items() if move is True}
    if not moved:
        return [int(binding["success"])] * 2
    if not binding["causes_ok"] or any(labels[i] is False for i in moved):
        return [0, 0]
    uncertain = any(labels[i] is None for i in moved)
    for anchor in binding["extras"]:
        # A known primary extra, a kept extra, or an extra with no plausible
        # source among these moves cannot be paid off by removing another item.
        if moved.isdisjoint(anchor["candidates"]):
            return [0, 0]
        if anchor["item"] is None:
            uncertain = True
    return [0, 1] if uncertain else [1, 1]
