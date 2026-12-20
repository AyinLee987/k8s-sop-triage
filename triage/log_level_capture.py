"""Opt-in observation of omitted occurrences in one trusted, pinned log invocation.

The only private payload exported to a receipt is a level histogram. No
requests, bodies, filter strings, source row references or hashes leave it.
"""

from __future__ import annotations

from hashlib import sha256

from triage import (
    log_control,
    log_filter_counts,
    log_funnel,
    log_preview,
    log_severity,
    log_stages,
    log_window_delta,
)


def _require(condition):
    if not condition:
        raise ValueError("inconsistent omitted level observation")


def measure(logs, params, window, result, reads, *, current_evidence=False):
    """Validate the bounded literal predicates and exact ordered suffix in the original filter."""
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    _require(0 < len(shown) < available and len(shown) == params["limit"])
    _require(log_control._identified(params["namespace"], params["pod_name"], log_stages._scope(params)))
    failed = log_filter_counts._previous_failed(reads, len(logs), combine=True)
    _require(not failed or current_evidence is True)
    _require(0 < len(logs) <= log_severity._MAX_ROWS)
    if params["end_time"]:
        _require(window == log_window_delta.requested(params))
    elif params["start_time"]:
        _require(window[0] > 0 and window[1] - window[0] == -int(params["start_time"]) * 1000)
    inc, exc = (log_filter_counts._matcher(params[k]) for k in ("filter", "exclude_filter"))
    omitted = available - len(shown)
    seen = miss = drop = last = chars = 0
    prefix = []
    label = logs[0].container
    _require(label in ("server", params["pod_name"] + "/server"))
    for line in logs:
        stamp, text = line.timestamp_ms, line.content
        _require(type(stamp) is int and 0 < stamp and stamp >= last and line.container == label)
        last = stamp
        _require(type(text) is str)
        chars += len(text)
        _require(chars <= log_severity._MAX_CHARS and text.splitlines() == [text])
        if inc and not inc.search(text):
            miss += 1
            continue
        if exc and exc.search(text):
            drop += 1
            continue
        if window and not window[0] <= stamp <= window[1]:
            continue
        if seen < omitted:
            prefix.append(text)
        else:
            _require(seen < available and shown[seen - omitted] is line)
        seen += 1
    _require((seen, miss, drop) == (available, removed, excluded))
    levels = log_severity.summarize(prefix)
    _require(levels and sum(levels[k] for k in ("alert", "other", "unknown")) == omitted)
    if failed and not levels["alert"]:
        return None
    return {
        "check": "levels",
        "total": len(logs),
        "available": available,
        "shown": len(shown),
        "matched": len(logs) - removed,
        "excluded": excluded,
        **({"current_hits": levels["alert"]} if failed else {"levels": levels}),
        "digest": sha256("\n".join(line.content for line in shown).encode()).digest(),
    }


def finish(data, params, text):
    """Discard the temporary suffix digest after reconciling the actual formatted message."""
    body, footer = log_preview.split_output(text)
    _require(footer and sha256(body.encode()).digest() == data["digest"])
    omitted = data["available"] - data["shown"]
    counts = (data["total"], data["shown"], data["available"], omitted)
    _require(log_funnel._text_counts(params, footer, counts) == (data["matched"], data["excluded"]))
    if "current_hits" in data:
        return {"check": "current_alerts", "previous": "failed", "hidden_alerts": data["current_hits"]}
    return {
        "check": "levels",
        "available": data["available"],
        "shown": data["shown"],
        "omitted": omitted,
        "levels": data["levels"],
    }
