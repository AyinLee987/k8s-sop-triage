"""Per-call, private log diagnostics for a trusted, verified Holmes Python tool.

No installation or global patching. The caller supplies the already verified
fetch function and owns the decision to invoke it. Only use synthetic readers
in a test. Never retry a call after the fetch path has begun.
"""

from __future__ import annotations

from functools import partial
from types import FunctionType, SimpleNamespace

from triage import (
    holmes_io,
    log_filter_choice,
    log_filter_counts,
    log_funnel,
    log_level_capture,
    log_stages,
    log_window_delta,
)


def _require(ok):
    if not ok:
        raise ValueError("inconsistent local filter observation")


def _local(fn, **overrides):
    """Bind the pinned definition to a shallow namespace copy owned by this invocation."""
    _require(type(fn) is FunctionType and not fn.__closure__ and overrides.keys() <= fn.__globals__.keys())
    bound = FunctionType(fn.__code__, {**fn.__globals__, **overrides}, fn.__name__, fn.__defaults__)
    bound.__kwdefaults__ = fn.__kwdefaults__
    return bound


def _source(result):
    code = result.return_code
    _require(type(result.logs) is list and type(result.has_multiple_containers) is bool)
    failed = holmes_io.reported_error(result.error)
    if code is None and not failed:
        status = "unknown"
    elif type(code) is int and code == 0 and not failed:
        status = "read"
    elif (type(code) is int and code != 0) or failed:
        status = "failed"
    else:
        status = "unknown"
    _require(status != "failed" or not result.logs)
    return status, len(result.logs), result.has_multiple_containers, code


def _measure(logs, params, window, result, reads):
    """Source failure takes precedence over precision, which takes precedence over text."""
    current = dict(reads).get(False)
    _require(len(reads) == 2 and current)
    source_only = current[0] != "read" or not logs
    delta = desired = None
    if not source_only and params["end_time"]:
        desired = log_window_delta.requested(params)
        if not desired:
            return None
        if window != desired:
            delta = log_window_delta.observe(logs, params, window, result)
            if delta is None or (result[1] and delta["effect"] == "unchanged"):
                return None
    if result[1] and not source_only and not delta:
        return None
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    data = {
        "total": len(logs),
        "matched": len(logs) - removed,
        "excluded": excluded,
        "available": available,
        "shown": len(shown),
    }
    if source_only:
        return {**data, "check": "source"}
    if delta:
        # Text-stage counters precede time filtering. If both windows are
        # empty the same zero-length output is valid for either interval.
        projected = None
        if not available and delta["effect"] == "unchanged":
            projected = log_filter_choice.diagnose(logs, params, desired, result)
        return {**data, "check": "precision", "delta": delta, "if_aligned": projected}
    observation = log_filter_counts.observe_empty(logs, params, window, result)
    return {**data, **observation} if observation is not None else None


def _bind(
    original,
    tool,
    params,
    *,
    omitted_levels=False,
    cart_pairs=False,
    payment_entries=False,
    excluded_events=False,
    cart_completions=False,
    cart_rows=None,
    current_evidence=False,
    window_bounds=False,
    source_status=False,
):
    modes = (omitted_levels, cart_pairs, payment_entries, excluded_events, cart_completions, window_bounds)
    _require(type(source_status) is bool and not (source_status and any(modes[:-1])))
    _require(all(type(mode) is bool for mode in modes) and sum(modes) <= 1)
    _require(type(current_evidence) is bool and (not current_evidence or omitted_levels or payment_entries))
    capture = log_level_capture if omitted_levels else None
    if cart_pairs:
        from triage import cart_capture

        capture = cart_capture
    if payment_entries:
        from triage import charge_capture

        capture = charge_capture
    if excluded_events:
        from triage import log_exclusion_capture

        capture = log_exclusion_capture
    if cart_completions:
        from triage import cart_write_repair

        capture = cart_write_repair
    if window_bounds:
        from triage import log_window_capture

        capture = log_window_capture
    if source_status:
        from triage import log_reader_overlap, log_source_capture, log_streams

        capture = log_source_capture
    measure = capture.measure if capture else _measure
    if cart_rows is not None:
        _require(cart_completions)
        measure = partial(measure, cart_rows=cart_rows)
    if source_status:
        measure = partial(measure, with_window=window_bounds)
    if current_evidence:
        measure = partial(measure, current_evidence=True)
    env = original.__globals__
    base = env["filter_logs"]
    window_type = env["TimeFilter"]
    _require(
        original.__name__ == "fetch_pod_logs" and base.__name__ == "filter_logs" and base.__globals__ is env
    )
    expected = params.model_dump()
    _require(log_stages._scope(expected))
    reads = []
    groups = []
    streams = []
    observations = []
    windows = []

    def read(request, previous):
        reply = tool._fetch_kubectl_logs(request, previous=previous)
        try:
            _require(type(previous) is bool and request is params)
            source = _source(reply)
        except Exception:  # noqa: BLE001 - never alter a completed backend result
            source = None
        reads.append((previous, source))
        if source_status:
            streams.append(log_streams.snapshot(reply, source, previous, expected.get("pod_name")))
            groups.append(
                log_reader_overlap.snapshot(reply, source, expected.get("pod_name"), previous=previous)
            )
        return reply

    def clock(**kwargs):
        bound = window_type(**kwargs)
        try:
            windows.append((bound.start_ms, bound.end_ms))
        except Exception:  # noqa: BLE001 - preserve the original constructor result
            windows.append(None)
        return bound

    original_filter = _local(base, TimeFilter=clock)

    def measured(logs, request):
        result = original_filter(logs, request)
        try:
            _require(request is params and len(windows) == int(bool(expected["start_time"])))
            options = {"streams": streams} if source_status else {}
            data = measure(logs, expected, windows[0] if windows else None, result, reads, **options)
            if source_status and (overlap := log_reader_overlap.measure(groups, logs, result[0])):
                data["overlap"] = overlap
            observations.append(data)
        except Exception:  # noqa: BLE001 - diagnostics do not control filtering
            observations.append(None)
        finally:
            groups.clear()
            streams.clear()
        return result

    def finish(response):
        status = getattr(response.status, "value", response.status)
        if status not in ("success", "no_data"):
            return None
        _require(holmes_io._same_json(params.model_dump(), expected))
        _require(
            holmes_io._same_json(response.params, expected)
            and not holmes_io.reported_error(getattr(response, "error", None))
        )
        _require(len(observations) == 1 and observations[0] is not None and len(reads) == 2)
        data = observations[0]
        by_source = dict(reads)
        current, previous = by_source[False], by_source[True]
        _require(current and previous and current[1] + previous[1] == data["total"])
        # Pinned merge prefers the last nonempty source, current wins ties.
        selected = previous if previous[1] and not current[1] else current
        _require(holmes_io._same_json(response.return_code, selected[3]))
        if status == "success":
            _require(data["available"] > 0 and data["shown"] > 0)
            page = log_funnel.visible_totals(expected, response.data)
            fields = ("total", "available", "shown")
        else:
            _require(data["available"] == data["shown"] == 0)
            page = log_stages.parse_page(expected, response.data)
            fields = ("total", "matched", "excluded")
        _require(page and page["multiple_containers"] == (current[2] or previous[2]))
        _require(all(page[k] == data[k] for k in fields))
        result = {
            "current": current[0],
            "previous": previous[0],
            "current_rows": current[1],
            "previous_rows": previous[1],
            "multiple_containers": page["multiple_containers"],
            "total": data["total"],
        }
        if capture:
            _require(
                (excluded_events or cart_completions or window_bounds or source_status or status == "success")
                and (not page["multiple_containers"] or (source_status and data.get("streams") == "partial"))
            )
            note = capture.finish(data, expected, response.data)
            if source_status or cart_completions:
                return {"current": current[0], "previous": previous[0], **note}
            if current_evidence and previous[0] == "failed":
                # Never export full-coverage totals or an apparent zero for the missing source.
                _require(note["previous"] == "failed")
                return note
            return {**result, **note}
        # Only describe the rows actually retrieved. The previous container
        # may not exist. Do not treat a failure to read it as proof of absence.
        if data.get("check") == "source":
            if current[0] != "read":
                return {**result, "check": "source"}
            return {**result, "check": "source", "inside": 0, "outside": 0, "bypassed": 0, "unbounded": 0}
        if data.get("check") == "precision":
            return {**result, "check": "precision", "delta": data["delta"], "if_aligned": data["if_aligned"]}
        return {**result, **log_filter_choice._explain(data)}

    return _local(original, filter_logs=measured), SimpleNamespace(_fetch_kubectl_logs=read), finish


def profile(
    fetch,
    tool,
    params,
    *,
    omitted_levels=False,
    cart_pairs=False,
    payment_entries=False,
    excluded_events=False,
    cart_completions=False,
    cart_rows=None,
    current_evidence=False,
    window_bounds=False,
    source_status=False,
):
    """Obtain the very same response plus a private note. Never dispatch twice."""
    try:
        bound, reader, finish = _bind(
            fetch,
            tool,
            params,
            omitted_levels=omitted_levels,
            cart_pairs=cart_pairs,
            payment_entries=payment_entries,
            excluded_events=excluded_events,
            cart_completions=cart_completions,
            cart_rows=cart_rows,
            current_evidence=current_evidence,
            window_bounds=window_bounds,
            source_status=source_status,
        )
    except Exception:  # noqa: BLE001 - unsupported setup must preserve the original call
        return fetch(tool, params), None
    response = bound(reader, params)
    try:
        note = finish(response)
    except Exception:  # noqa: BLE001 - keep a successful fetch even if the note fails
        note = None
    return response, note


def describe(info):
    if not info:
        return ""
    if info.get("check") == "cart_completions":
        from triage import cart_write_repair

        return cart_write_repair.describe(info)
    if info.get("check") == "sources":
        from triage import log_source_capture

        return log_source_capture.describe(info)
    if info.get("check") == "window":
        from triage import log_window_capture

        return log_window_capture.describe(info)
    if info.get("check") == "excluded_events":
        from triage import log_exclusion_capture

        return log_exclusion_capture.describe(info)
    if info.get("check") in ("payment_entries", "current_payment_entries"):
        from triage import charge_capture

        return charge_capture.describe(info)
    if info.get("check") == "cart_pairs":
        from triage import cart_capture

        return cart_capture.describe(info)
    if info.get("check") == "current_alerts":
        return (
            f"当前容器因展示上限省略的行中，核实到 {info['hidden_alerts']} 行警告或更高级别的日志。"
            "上一容器实例读取失败，历史未知。无法据此判断业务是否失败。"
        )
    if info.get("check") == "levels":
        levels = info["levels"]
        return (
            f"本次筛选后有 {info['omitted']} 行未展示。其中 {levels['alert']} 行为警告或更高级别，"
            f"{levels['unknown']} 行级别未知。仅描述已读取的日志，无法据此判断业务是否失败。"
        )
    if info["current"] != "read":
        return "当前容器读取未能核实。请先检查日志来源。"
    parts = [f"仅比较本次取得的行。当前容器 {info['current_rows']} 行。"]
    if info["previous"] == "read":
        parts.append(f"上一个容器 {info['previous_rows']} 行。")
    else:
        parts.append("上一个容器的读取未能核实，不能确认有无历史日志。")
    if info["multiple_containers"]:
        parts.append("行数是多容器合计。")
    if info["check"] == "precision":
        parts.append("先核对时间精度。")
        parts.append(log_window_delta.describe(info["delta"]))
        if not info["if_aligned"]:
            return "".join(parts)
        parts.append("如果改用请求中的毫秒边界，结果仍为空。")
        info = info["if_aligned"]
    if info.get("groups") and info["bypassed"]:
        parts.append("以下对文本条件的判断只覆盖有容器时刻且位于窗口内的行。")
    parts.append(log_filter_choice.describe(info))
    return "".join(parts)
