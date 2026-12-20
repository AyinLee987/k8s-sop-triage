"""Optional private aggregate for already-read, in-window cart errors hidden by an include filter.

Never attach this diagnostic to the agent's original reply. The observation
uses one verified invocation and cannot be reconstructed from the page alone.
"""

from __future__ import annotations

from collections import Counter
from hashlib import sha256

from triage import (
    cart_gap_coach,
    cart_rpc_review,
    log_control,
    log_filter_counts,
    log_funnel,
    log_preview,
    log_severity,
    log_stages,
    log_time,
    log_window_delta,
)
from triage import (
    visible_failures as vf,
)


def _require(ok):
    if not ok:
        raise ValueError("unsupported cart log observation")


def _inputs(logs, params, window, result, reads):
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    _require(
        log_stages._scope(params) == "frontend"
        and log_control._identified("boutique", params["pod_name"], "frontend")
    )
    _require(len(reads) == 2 and all(type(k) is bool for k, _ in reads))
    sources = dict(reads)
    _require(sources.keys() == {True, False})
    for previous, expected in ((True, 0), (False, len(logs))):
        status, count, multi, code = sources[previous]
        _require(type(count) is int and count == expected and multi is False and type(code) is int)
        # A failed --previous command supplies no rows. This says nothing
        # about the previous instance, but all usable rows are current.
        _require((status == "read" and code == 0) or (previous and status == "failed" and code != 0))
    _require(not params["exclude_filter"] and excluded == 0 and 0 < len(logs) <= log_severity._MAX_ROWS)
    _require(shown and len(shown) == min(available, params["limit"] or available))
    if params["end_time"]:
        _require(window == log_window_delta.requested(params))
    elif params["start_time"]:
        _require(window[0] > 0 and window[1] - window[0] == -int(params["start_time"]) * 1000)
    return shown, available, removed, sources[True][0] == "failed"


def _retained(logs, params, window, parts, shown, available, removed):
    selected = []
    source = []
    eligible = set()
    last = chars = matched = 0
    # The pinned parser strips one prefix component. Short fixtures
    # rely on the trusted reader, kubectl keeps the requested Pod name.
    label = logs[0].container
    _require(label in ("server", params["pod_name"] + "/server"))
    for row in logs:
        stamp, text = row.timestamp_ms, row.content
        _require(type(stamp) is int and 0 < stamp and last <= stamp and row.container == label)
        last = stamp
        _require(
            type(text) is str and 0 < len(text) <= log_severity._MAX_LINE and text.splitlines() == [text]
        )
        chars += len(text)
        _require(chars <= log_severity._MAX_CHARS and not log_severity._too_deep(text))
        source.append(text)
        positive = cart_gap_coach._matches(text, parts)
        matched += int(positive)
        if window and not window[0] <= stamp <= window[1]:
            continue
        eligible.add(len(source))
        if positive:
            selected.append((len(source), row))
    # Literal matches are sufficient, not necessary, for the supported
    # patterns. Exact global count equality rules out any extra regex hits.
    _require(matched == len(logs) - removed and len(selected) == available)
    tail = selected[-len(shown) :]
    _require(all(a is b for (_, a), b in zip(tail, shown, strict=True)))
    return "\n".join(source), eligible, {i for i, _ in tail}


def _in_window(row, window):
    stamp = log_time.timestamp_ns(row.get("timestamp"))
    return (
        "time" not in row
        and stamp is not None
        and (not window or window[0] * 1_000_000 <= stamp <= window[1] * 1_000_000)
    )


def _ordered(key, kinds, facts):
    if vf._START not in kinds:
        return True
    start = log_time.timestamp_ns(facts[key, vf._START].get("timestamp"))
    error = log_time.timestamp_ns(facts[key, vf._ERROR].get("timestamp"))
    return (
        "time" not in facts[key, vf._START]
        and start is not None
        and error is not None
        and start <= error
        and kinds[vf._START] < kinds[vf._ERROR]
    )


def _counts(params, source, eligible, displayed, window):
    pod = params["pod_name"]
    _require(vf._single_origin(source, params))
    facts, ids, conflicts = {}, {}, set()
    # Cross-window contradictions can veto but never supply an event.
    stream = vf._collect(source, pod, pod, ids, facts, conflicts, check_start=True, single_stream=True)
    targets = {key: kinds for key, kinds in stream.items() if kinds.get(vf._DONE) in displayed}
    positions = {kinds[vf._DONE]: key for key, kinds in targets.items()}
    paired = Counter()
    total = 0
    for item in vf._observations(targets, facts, conflicts):
        if (item.method, item.path, item.status) != ("GET", "/cart", 500):
            continue
        key = positions[item.completion_line]
        if not _in_window(facts[key, vf._DONE], window):
            continue
        total += 1
        if item.error_line not in eligible or not _in_window(facts[key, vf._ERROR], window):
            continue
        state, rpc, _ = cart_rpc_review._group(item)
        if state == "caller" and _ordered(key, targets[key], facts):
            paired[rpc] += 1
    return total, dict(sorted(paired.items()))


def measure(logs, params, window, result, reads):
    shown, available, removed, previous_failed = _inputs(logs, params, window, result, reads)
    parts = cart_gap_coach._terms(params["filter"])
    _require(parts)
    source, eligible, displayed = _retained(logs, params, window, parts, shown, available, removed)
    total, paired = _counts(params, source, eligible, displayed, window)
    if not paired:
        return None
    body = "\n".join(row.content for row in shown)
    return {
        **({"previous_failed": True} if previous_failed else {}),
        "total": len(logs),
        "available": available,
        "matched": len(logs) - removed,
        "excluded": 0,
        "shown": len(shown),
        "targets": total,
        "paired": paired,
        "digest": sha256(body.encode()).digest(),
    }


def finish(data, params, text):
    body, _ = log_preview.split_output(text)
    _require(sha256(body.encode()).digest() == data["digest"])
    counts = log_funnel.filtering(params, text)
    _require(counts and all(counts[k] == data[k] for k in counts))
    note = {"check": "cart_pairs", "targets": data["targets"], "paired": data["paired"]}
    if data.get("previous_failed"):
        note["previous"] = "failed"
    return note


def describe(info):
    pairs = "、".join(f"{site} {n} 笔" for site, n in info["paired"].items())
    scope = (
        "仅复核本次读到的当前容器日志。上一容器实例的日志读取失败，无法确认其历史记录。"
        if info.get("previous") == "failed"
        else "仅复核本次同容器读取的记录。"
    )
    return (
        f"{scope}有时间窗时，容器和应用时刻均须在窗内。页面中可核实的 {info['targets']} 笔购物车 500 里，"
        f"以下调用的错误行被包含条件滤掉，按请求配对得到 {pairs}。"
        "这些是调用方错误，无法证明接收端身份或业务方法执行次数。"
    )
