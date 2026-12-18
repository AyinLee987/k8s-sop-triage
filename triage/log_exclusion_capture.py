"""Count recognized recommendation events behind a literal exclusion on this read.

Observe the original sorted occurrences and actual container window. No
second read, inferred hidden text, identifiers or changes to the response.
"""

from __future__ import annotations

import re
from hashlib import sha256

from triage import (
    holmes_io,
    log_control,
    log_filter_counts,
    log_funnel,
    log_preview,
    log_severity,
    log_stages,
    log_window_delta,
    recommendation_match,
)

_TASK = re.compile(r'"taskName"\s*:\s*null\s*[,}]')
_KEYS = {"timestamp", "name", "severity", "message", "taskName"}


def _require(ok):
    if not ok:
        raise ValueError("inconsistent exclusion observation")


def _recognized(text, window):
    """Count only the exact, single-null schema with an independent application time."""
    if text.lower().count("null") != 1 or not _TASK.search(text) or log_severity._too_deep(text):
        return False
    try:
        row = holmes_io.parse_object(text)
        if (
            row.keys() != _KEYS
            or row["taskName"] is not None
            or type(row["timestamp"]) not in (float, int)
            or log_severity._group(text) == "unknown"
        ):
            return False
        records = recommendation_match._recommend(text)
        if records:
            stamp_ns, _ = records[0]
            return window[0] * 1_000_000 <= stamp_ns <= window[1] * 1_000_000
    except (ValueError, ArithmeticError, RecursionError):
        pass
    return False


def _scope(logs, params, window, reads):
    service = log_stages._scope(params)
    _require(service == "recommendationservice" and params["exclude_filter"] == "null")
    _require(log_control._identified(params["namespace"], params["pod_name"], service))
    _require(window and window[0] > 0 and window[1] > window[0])
    if params["end_time"]:
        _require(window == log_window_delta.requested(params))
    else:
        _require(window[1] - window[0] == -int(params["start_time"]) * 1000)
    _require(len(reads) == 2 and {k for k, _ in reads} == {False, True})
    _require(all(src and src[0] == "read" and not src[2] for _, src in reads))
    _require(0 < len(logs) <= log_severity._MAX_ROWS and sum(src[1] for _, src in reads) == len(logs))
    _require(len({id(row) for row in logs}) == len(logs))
    # The pinned parser drops the first component. A bare 'server' cannot
    # distinguish this pod from any other short prefix ending in '/server'.
    expected = params["pod_name"] + "/server"
    previous = chars = 0
    for row in logs:
        stamp, text = row.timestamp_ms, row.content
        _require(type(stamp) is int and 0 < stamp and stamp >= previous and row.container == expected)
        previous = stamp
        _require(type(text) is str and 0 < len(text) <= log_severity._MAX_LINE)
        chars += len(text)
        _require(chars <= log_severity._MAX_CHARS and text.splitlines() == [text])


def measure(logs, params, window, result, reads):
    """Compute the tail with exactly the exclusion cleared, keeping input order and ties."""
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    _require(excluded > 0)
    _scope(logs, params, window, reads)
    # Check counters, identity and order of the actual visible suffix first.
    counts = log_filter_counts.observe(logs, params, window, result)
    _require(counts)
    cleared = next(option for option in counts["options"] if option["clear"] == ["exclude_filter"])
    include = log_filter_counts._matcher(params["filter"])
    rank = inside = events = visible = retained = 0
    for line in reversed(logs):
        if not window[0] <= line.timestamp_ms <= window[1]:
            continue
        if include and not include.search(line.content):
            continue
        rank += 1
        displayed = rank <= cleared["shown"]
        if "null" not in line.content.lower():
            retained += displayed
            continue
        inside += 1
        if _recognized(line.content, window):
            events += 1
            visible += displayed
    _require(rank == cleared["inside"] == available + inside and retained <= len(shown))
    return {
        "check": "excluded_events",
        "total": len(logs),
        "matched": len(logs) - removed,
        "excluded": excluded,
        "available": available,
        "shown": len(shown),
        "inside": inside,
        "events": events,
        "visible_without_exclusion": visible,
        "displaced": len(shown) - retained,
        "digest": sha256("\n".join(line.content for line in shown).encode()).digest(),
    }


def finish(data, params, text):
    """Only the delivered baseline can be checked byte for byte. The alternative is a projection."""
    body, footer = log_preview.split_output(text)
    _require(footer and sha256(body.encode()).digest() == data["digest"])
    if data["shown"]:
        page = log_funnel._formatted_totals(params, text, stages=True)
        _require(page and all(page[k] == data[k] for k in ("available", "shown")))
    else:
        page = log_stages.parse_page(params, text)
    _require(page and not page["multiple_containers"])
    _require(all(page[k] == data[k] for k in ("total", "matched", "excluded")))
    return {k: v for k, v in data.items() if k not in ("digest", "total")}


def describe(info):
    return (
        f"本次读取中，文本 null 排除 {info['excluded']:,} 行，其中 {info['inside']:,} 行在容器时间窗内。"
        f"按业务格式核实了 {info['events']:,} 行推荐列表接收记录，应用时间也在窗内且仅任务字段为空值。"
        f"固定这些输入并只去掉排除条件，按原行数上限可保留其中 {info['visible_without_exclusion']:,} 行，"
        f"另有 {info['displaced']:,} 行原先可见的内容会被挤出。尚未考虑模型消息长度限制。"
        "按日志行计数，不能推断独立请求数、故障原因或再次查询的结果。"
    )
