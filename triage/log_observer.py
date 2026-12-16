"""Per-call, private log diagnostics for a trusted, verified Holmes Python tool.

No installation or global patching. The caller supplies the already verified
fetch function and owns the decision to invoke it. Only use synthetic readers
in a test. Never retry a call after the fetch path has begun.
"""

from __future__ import annotations

from types import FunctionType, SimpleNamespace

from triage import holmes_io, log_filter_choice, log_filter_counts, log_stages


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


def _bind(original, tool, params):
    env = original.__globals__
    base = env["filter_logs"]
    window_type = env["TimeFilter"]
    _require(
        original.__name__ == "fetch_pod_logs" and base.__name__ == "filter_logs" and base.__globals__ is env
    )
    expected = params.model_dump()
    _require(log_stages._scope(expected))
    reads = []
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
            if result[1] == 0:
                data = log_filter_counts.observe_empty(logs, expected, windows[0] if windows else None, result)
            else:
                data = None
            observations.append(data)
        except Exception:  # noqa: BLE001 - diagnostics do not control filtering
            observations.append(None)
        return result

    def finish(response):
        if getattr(response.status, "value", response.status) != "no_data":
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
        page = log_stages.parse_page(expected, response.data)
        _require(page and page["multiple_containers"] == (current[2] or previous[2]))
        _require(all(page[k] == data[k] for k in ("total", "matched", "excluded")))
        result = {
            "current": current[0],
            "previous": previous[0],
            "current_rows": current[1],
            "previous_rows": previous[1],
            "multiple_containers": page["multiple_containers"],
            "total": data["total"],
        }
        # Only describe the rows actually retrieved. The previous container
        # may not exist. Do not treat a failure to read it as proof of absence.
        if current[0] != "read":
            return {**result, "check": "source"}
        return {**result, **log_filter_choice._explain(data)}

    return _local(original, filter_logs=measured), SimpleNamespace(_fetch_kubectl_logs=read), finish


def profile(fetch, tool, params):
    """Obtain the very same response plus a private note. Never dispatch twice."""
    try:
        bound, reader, finish = _bind(fetch, tool, params)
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
    if info["current"] != "read":
        return "当前容器读取未能核实。请先检查日志来源。"
    parts = [f"仅比较本次取得的行。当前容器 {info['current_rows']} 行。"]
    if info["previous"] == "read":
        parts.append(f"上一个容器 {info['previous_rows']} 行。")
    else:
        parts.append("上一个容器的读取未能核实，不能确认有无历史日志。")
    if info["multiple_containers"]:
        parts.append("行数是多容器合计。")
    if info.get("groups") and info["bypassed"]:
        parts.append("以下对文本条件的判断只覆盖有容器时刻且位于窗口内的行。")
    parts.append(log_filter_choice.describe(info))
    return "".join(parts)
