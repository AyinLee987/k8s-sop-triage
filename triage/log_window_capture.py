"""Call-local offsets from the actual Holmes TimeFilter, including unchanged nonempty pages."""

from __future__ import annotations

from hashlib import sha256

from triage import (
    log_control,
    log_filter_counts,
    log_funnel,
    log_pages,
    log_preview,
    log_severity,
    log_stages,
    log_window_delta,
)


def _require(ok):
    if not ok:
        raise ValueError("inconsistent log window observation")


def measure(logs, params, window, result, reads):
    """Check the filter that actually ran. A time comparison cannot certify source coverage."""
    requested = log_window_delta.requested(params)
    _require(
        requested
        and log_control._identified(params["namespace"], params["pod_name"], log_stages._scope(params))
    )
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    _require(0 < len(shown) == available <= len(logs) <= log_severity._MAX_ROWS)
    # The current read must have succeeded. A failed --previous read is reported separately.
    log_filter_counts._previous_failed(reads, len(logs), combine=True)
    label = logs[0].container
    _require(label in ("server", params["pod_name"] + "/server"))
    size = 0
    for row in logs:
        _require(row.container == label and type(row.timestamp_ms) is int and row.timestamp_ms > 0)
        _require(type(row.content) is str)
        size += len(row.content)
        _require(size <= log_severity._MAX_CHARS and row.content.splitlines() == [row.content])
    # Also checks the actual ordered row identities, supported literals and valid clock conversions.
    _require(log_window_delta.observe(logs, params, window, result) is not None)
    return {
        "total": len(logs),
        "matched": len(logs) - removed,
        "excluded": excluded,
        "shown": available,
        "available": available,
        "start_shift_ms": window[0] - requested[0],
        "end_shift_ms": window[1] - requested[1],
        "digest": sha256("\n".join(row.content for row in shown).encode()).digest(),
    }


def finish(data, params, text):
    """Discard the body digest. Do not export timestamps, raw arguments, or any row data."""
    body, footer = log_preview.split_output(text)
    _require(footer and sha256(body.encode()).digest() == data["digest"])
    _require(log_pages._time_bounds(params, footer, require_closed=True))
    counts = (data["total"], data["shown"], data["available"], 0)
    _require(log_funnel._text_counts(params, footer, counts) == (data["matched"], data["excluded"]))
    return {"check": "window", "start_shift_ms": data["start_shift_ms"], "end_shift_ms": data["end_shift_ms"]}


def describe(info):
    """Explain only the observed bounds, never how many unseen business events occurred."""
    a, b = info["start_shift_ms"], info["end_shift_ms"]
    _require(all(type(x) is int and -999 <= x <= 0 for x in (a, b)))
    if a == b == 0:
        timing = "筛选起止时间均与请求一致。"
    else:
        start = f"起点比请求早 {-a} 毫秒" if a else "起点与请求一致"
        end = f"终点比请求早 {-b} 毫秒" if b else "终点与请求一致"
        timing = f"实际筛选{start}，{end}。"
    prior = "前一容器读取失败。" if info["previous"] == "failed" else ""
    return timing + prior + "仅描述本次读到的日志所用的时间范围。"
