"""Hold the original rows and the original time test fixed. Never execute a filter."""

from __future__ import annotations

from itertools import combinations, product

from triage import (
    grading_feedback,
    holmes_io,
    log_claim_evidence,
    log_pages,
    log_retry_bounds,
    log_stages,
    trajectory,
    turn_replay,
)

_TEXT = ("filter", "exclude_filter")


def _require(ok):
    if not ok:
        raise ValueError("inconsistent empty log evidence")


def _possibilities(include, exclude, window):
    # Keep each line in one bucket. Time is latent for rows eliminated
    # before it was checked, even for a fully specified absolute window.
    patterns = tuple(dict.fromkeys(p for p in (include, exclude) if p))
    words = tuple(map(log_retry_bounds._literals, patterns))
    buckets = [set(), set(), set()]
    for flags in product((False, True), repeat=len(patterns)):
        if not log_retry_bounds._possible(words, flags):
            continue
        match = dict(zip(patterns, flags, strict=True))
        hit, drop = match.get(include, True), match.get(exclude, False)
        bucket = 0 if not hit else 1 if drop else 2
        if window:
            buckets[bucket].add((hit, drop, False))
        if bucket != 2:
            buckets[bucket].add((hit, drop, True))
    return buckets


def _option(clear, sizes, buckets):
    lo = hi = lost_lo = lost_hi = 0
    for size, states in zip(sizes, buckets, strict=True):
        if not size:
            continue
        _require(states)
        # Compare both outcomes on each *same* hypothetical line. Subtracting
        # independent extrema can falsely imply that another removal helps.
        visible, missing = set(), set()
        for hit, drop, keep_time in states:
            keep = keep_time and (hit or "filter" in clear) and (not drop or "exclude_filter" in clear)
            visible.add(keep)
            missing.add(keep_time and not keep)
        lo += size * min(visible)
        hi += size * max(visible)
        lost_lo += size * min(missing)
        lost_hi += size * max(missing)
    return {"clear": list(clear), "eligible": [lo, hi], "additional_if_clear_both": [lost_lo, lost_hi]}


def compare(params, *, total, matched, excluded):
    """Bounds before the display cap. A clear list describes a contrast, not a requested mutation."""
    _require(log_stages._scope(params))
    inc, exc = params["filter"], params["exclude_filter"]
    window = bool(params["start_time"] or params["end_time"])
    log_stages.bounds(
        total,
        matched,
        excluded,
        include=bool(inc),
        exclude=bool(exc),
        window=window,
        identical=bool(inc and inc == exc),
    )
    sizes = (total - matched, excluded, matched - excluded)
    buckets = _possibilities(inc, exc, window)
    active = tuple(k for k in _TEXT if params[k])
    rows = [_option(combo, sizes, buckets) for n in range(len(active) + 1) for combo in combinations(active, n)]
    _require(rows[0]["eligible"] == [0, 0] and rows[-1]["additional_if_clear_both"] == [0, 0])
    full = rows[-1]["eligible"]
    minimal = []
    if full[1]:
        for option in rows[1:]:
            if option["additional_if_clear_both"][1] == 0 and not any(
                set(existing) <= set(option["clear"]) for existing in minimal
            ):
                minimal.append(option["clear"])
    return {"without_text": full, "minimal": minimal, "options": rows[1:]}


def inspect(raw):
    """Rebuild both sides of the request and the empty response before using any counters."""
    _require(not grading_feedback.FIELDS.intersection(raw))
    trace = trajectory.review(raw)
    view = log_stages.inspect(raw, trace)
    if not view:
        return []
    requests, replies = holmes_io.completed_tools(holmes_io.evidence_history(raw))
    args, conflicts = {}, {}
    events = log_pages.reviewed_events(raw, trace, args, conflicts=conflicts, allow_abstain=True)
    _require(events)
    by_call = {e["call"]: e for e in events}
    results = []
    for row in view["rows"]:
        n = row["call"]
        call = raw["tool_calls"][n - 1]
        cid = call["tool_call_id"]
        params = args[n]
        reply = replies[cid]
        status, body = turn_replay.visible_body(params, reply, "fetch_pod_logs")
        saved = call["result"]
        _require(
            n not in conflicts
            and log_claim_evidence._consistent(call, requests[cid], reply)
            and holmes_io._same_json(saved["params"], params)
            and status == "verified"
            and type(saved.get("data")) is str
            and body == saved["data"].replace("\r\n", "\n")
        )
        counts = {key: row[key] for key in ("total", "matched", "excluded")}
        results.append(
            {
                **{
                    k: row[k]
                    for k in (
                        "call",
                        "visible_from",
                        "service",
                        "stage",
                        "multiple_containers",
                        "identical",
                        "window",
                    )
                },
                "turn": by_call[n]["turn"],
                **counts,
                **compare(params, **counts),
            }
        )
    return results
