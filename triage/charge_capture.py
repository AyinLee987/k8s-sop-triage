"""Private entry counts from one verified payment fetch, including rows omitted by its display cap.

This observer has no access to the proposed answer, other queries or past
receipts. Count occurrences only. Neither requests nor orders are identified.
"""

from __future__ import annotations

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
    service_log_followup,
)


def _require(ok):
    if not ok:
        raise ValueError("unverified payment log capture")


def _inputs(logs, params, window, result, reads):
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    _require(log_stages._scope(params) == "paymentservice")
    _require(log_control._identified("boutique", params["pod_name"], "paymentservice"))
    _require(not params["filter"] and not params["exclude_filter"] and removed == excluded == 0)
    _require(window and log_window_delta.requested(params) == window and 0 < window[1] - window[0] <= 900_000)
    _require(0 < len(logs) <= log_severity._MAX_ROWS and len({id(row) for row in logs}) == len(logs))
    _require(
        params["limit"] and 0 < params["limit"] <= 200 and 0 < len(shown) == min(available, params["limit"])
    )
    return shown, available, log_filter_counts._previous_failed(reads, len(logs))


def _classify(text, pod, container_time, start, end):
    _require(len(text) <= log_severity._MAX_LINE and not log_severity._too_deep(text))
    row = holmes_io.parse_object(text)
    _require(row.get("namespace", "boutique") == "boutique")
    _require(all(row.get(k, pod) == pod for k in ("hostname", "pod", "pod_name")))
    _require(all(row.get(k, "server") == "server" for k in ("container", "container_name")))
    if service_log_followup._marker("paymentservice", row, pod) != "charge_invoked":
        return "other"
    if container_time == row["time"] == end:
        return "endpoint"
    if container_time < end and start <= row["time"] < end:
        return "inside"
    return "clock_conflict"


def measure(logs, params, window, result, reads, *, current_evidence=False):
    """Inspect sorted filter inputs in place, retaining no original log row."""
    shown, available, failed = _inputs(logs, params, window, result, reads)
    _require(not failed or current_evidence is True)
    omitted = available - len(shown)
    counts = {
        key: dict.fromkeys(("inside", "endpoint", "clock_conflict", "other"), 0)
        for key in ("hidden", "visible")
    }
    seen = last = chars = 0
    # One spelling throughout, including rows outside the window.
    label = logs[0].container
    _require(label in ("server", params["pod_name"] + "/server"))
    for row in logs:
        stamp, text = row.timestamp_ms, row.content
        _require(row.container == label and type(stamp) is int and 0 < stamp and stamp >= last)
        last = stamp
        _require(type(text) is str)
        chars += len(text)
        _require(chars <= log_severity._MAX_CHARS and text.splitlines() == [text])
        if not window[0] <= stamp <= window[1]:
            continue
        if seen >= omitted:
            _require(seen < available and shown[seen - omitted] is row)
        key = _classify(text, params["pod_name"], stamp, *window)
        counts["hidden" if seen < omitted else "visible"][key] += 1
        seen += 1
    _require(seen == available)
    hidden = counts["hidden"]["inside"]
    if failed and not hidden:
        return None
    return {
        "total": len(logs),
        "available": available,
        "shown": len(shown),
        **({"current_hits": hidden} if failed else {"counts": counts}),
        "digest": sha256("\n".join(r.content for r in shown).encode()).digest(),
    }


def finish(data, params, text):
    """Require the exact formatted suffix and drop the temporary digest."""
    body, _ = log_preview.split_output(text)
    _require(sha256(body.encode()).digest() == data["digest"])
    page = log_funnel.visible_totals(params, text)
    _require(
        page
        and not page["multiple_containers"]
        and all(page[k] == data[k] for k in ("total", "available", "shown"))
    )
    if "current_hits" in data:
        return {
            "check": "current_payment_entries",
            "previous": "failed",
            "hidden_entries": data["current_hits"],
        }
    return {
        "check": "payment_entries",
        "shown": data["shown"],
        "omitted": data["available"] - data["shown"],
        **data["counts"],
    }


def describe(info):
    if info["check"] == "current_payment_entries":
        return (
            f"当前容器因展示上限省略的行中，核实到 {info['hidden_entries']} 条窗内支付入口。"
            "上一容器实例读取失败，历史未知。入口行可能重复，不能据此判断订单数。"
        )
    visible, hidden = info["visible"], info["hidden"]
    return (
        f"本次展示 {info['shown']} 行，省略 {info['omitted']} 行。按起点计入、终点单列，"
        f"容器和应用时间均落在窗内的支付入口，展示部分 {visible['inside']} 条，省略部分 {hidden['inside']} 条。"
        f"另有 {visible['endpoint'] + hidden['endpoint']} 条恰在终点，"
        f"{visible['clock_conflict'] + hidden['clock_conflict']} 条的两个时钟对时段归属不一致。"
        "只统计本次读取中可识别的入口行，不能据此确认订单对应关系或排除支付。"
    )
