"""Per-invocation reader outcomes. Reading a file successfully cannot establish retention."""

from __future__ import annotations

from hashlib import sha256

from triage import (
    log_control,
    log_filter_counts,
    log_funnel,
    log_preview,
    log_severity,
    log_stages,
    log_streams,
    log_window_capture,
)


def _require(ok):
    if not ok:
        raise ValueError("unverified log reader outcome")


def _readers(reads, total, *, allow_multi=False):
    _require(len(reads) == 2 and all(type(key) is bool for key, _ in reads))
    sources = dict(reads)
    _require(sources.keys() == {True, False})
    count = 0
    for status, n, multi, code in sources.values():
        _require(type(n) is int and n >= 0 and (multi is False or (allow_multi and multi is True)))
        _require(code is None or type(code) is int)
        # A timeout has a recorded failure but no exit code. A missing code alone proves nothing.
        _require((status == "read" and code == 0) or (status == "failed" and n == 0 and code != 0))
        count += n
    _require(count == total and any(v[0] == "read" for v in sources.values()))


def measure(logs, params, window, result, reads, *, with_window, streams=None, server_groups=()):
    """Bind counts and body to this filter even when text, a cap or the input rules out a time claim."""
    _require(log_control._identified(params["namespace"], params["pod_name"], log_stages._scope(params)))
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    _require(
        len(logs) <= log_severity._MAX_ROWS and len(shown) == min(available, params["limit"] or available)
    )
    kind = None
    prefixed = False
    if log_streams.includes_helper(streams, logs, params["pod_name"]):
        kind, prefixed = log_streams.verify(streams, reads, logs, shown, server_groups=server_groups)
    else:
        label = logs[0].container if logs else "server"
        _require(label in ("server", params["pod_name"] + "/server"))
        size = 0
        for row in logs:
            _require(row.container == label and type(row.content) is str)
            size += len(row.content)
            _require(size <= log_severity._MAX_CHARS and row.content.splitlines() == [row.content])
    _readers(reads, len(logs), allow_multi=prefixed)
    body = "\n".join(f"{r.container}: {r.content}" if prefixed else r.content for r in shown)
    data = {
        "total": len(logs),
        "shown": len(shown),
        "available": available,
        "matched": len(logs) - removed,
        "excluded": excluded,
        "digest": sha256(body.encode()).digest(),
    }
    if kind:
        data["streams"] = kind
    elif with_window:
        try:
            data["window"] = log_window_capture.measure(logs, params, window, result, reads)
        except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
            pass  # Source observations make no claim about the timestamps or the requested interval.
    return data


def finish(data, params, text):
    body, footer = log_preview.split_output(text)
    _require(footer and sha256(body.encode()).digest() == data["digest"])
    page = (
        log_funnel._formatted_totals(params, text, stages=True)
        if data["shown"]
        else log_stages.parse_page(params, text)
    )
    _require(page and page["multiple_containers"] == (data.get("streams") == "partial"))
    _require(all(page[k] == data[k] for k in ("total", "matched", "excluded")))
    output = {"check": "sources"}
    if "streams" in data:
        output["streams"] = data["streams"]
    if "overlap" in data:
        output["overlap"] = data["overlap"]
    if "window" in data:
        output["window"] = log_window_capture.finish(data["window"], params, text)
    return output


def _extra(info):
    if "overlap" not in info:
        return ""
    counts = info["overlap"]
    _require(info["current"] == info["previous"] == "read")
    _require(type(counts) is dict and counts.keys() == {"pairs", "shown_pairs"})
    pairs, shown = counts["pairs"], counts["shown_pairs"]
    _require(type(pairs) is int and type(shown) is int and 0 < pairs <= log_severity._MAX_ROWS // 2)
    _require(0 <= shown <= pairs)
    return (
        f"两路按解析到的容器毫秒时间和完整正文匹配，筛选前有 {pairs} 对，本页有 {shown} 对。"
        "可能来自同一实例，不能据此直接去重。"
    )


def parts(info):
    current, previous = info["current"], info["previous"]
    _require(info["check"] == "sources" and current in ("read", "failed") and previous in ("read", "failed"))
    _require("read" in (current, previous))
    if previous == "failed":
        source = "默认查询成功，前一容器读取失败。"
    elif current == "failed":
        source = "默认查询失败，前一容器读取成功。"
    else:
        source = "默认及前一容器查询均成功。"
    if "streams" in info:
        _require(info.keys() == {"check", "current", "previous", "streams"})
        kind = info["streams"]
        if kind == "different":
            _require(current == previous == "read")
            return source + "筛选前两路的容器标签不同，不能当作同一容器的连续记录。", ""
        _require(current != previous and kind in ("partial", "helper"))
        if kind == "helper":
            return source + "已读行只有辅助容器标签，业务日志待核实。", ""
        return source + "另一侧含多个容器，无法判断失败端有哪些日志。", ""
    if "window" not in info:
        detail = "读取状态不能证明日志留存完整。" if current == previous else "无法判断失败端有无相关记录。"
    else:
        _require(current == "read" and info["window"]["check"] == "window")
        detail = log_window_capture.describe({**info["window"], "previous": previous}, with_sources=True)
    return source + detail, _extra(info)


def describe(info):
    return "".join(parts(info))
