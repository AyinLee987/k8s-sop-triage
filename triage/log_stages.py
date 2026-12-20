"""Where a successful empty log query ran out of rows, using only the tool's visible counters."""

from __future__ import annotations

import re

from triage.boutique import SERVICES
from triage.holmes_io import evidence_history
from triage.log_preview import split_output
from triage.log_time import NS
from triage.log_time import timestamp_ns as _ns
from triage.tool_evidence import result_problem, status_ok, unpack

_BAR = "=" * 80
_FIELDS = {"namespace", "pod_name", "filter", "exclude_filter", "start_time", "end_time", "limit"}
_COUNT = r"(?:0|[1-9][0-9]{0,2}(?:,[0-9]{3}){0,3})"
_STAGE = {"source": "输入", "include": "包含", "exclude": "排除", "time": "时间窗"}
_TOOL = "fetch_pod_logs"


def bounds(total, matched, excluded, *, include, exclude, window, identical):
    """Tight row bounds before the display limit, on the SAME input, for an empty result.

    Model the two text predicates as unconstrained except when known identical.
    The timestamp predicate includes the tool's behavior on missing timestamps.
    """
    if (
        any(type(n) is not int for n in (total, matched, excluded))
        or any(type(v) is not bool for v in (include, exclude, window, identical))
        or not 0 <= excluded <= matched <= total
        or (not include and matched != total)
        or (not exclude and excluded)
        or (not window and matched != excluded)
        or (identical and not (include and exclude and matched == excluded))
    ):
        raise ValueError("inconsistent empty page")
    # The exclusion and time tests were not evaluated on rows lost to the
    # include predicate. Only identical expressions force those rows to pass
    # the exclusion predicate. Dropping time recovers a known count.
    lost = total - matched
    return {
        "without_include": [0 if window or (exclude and not identical) else lost, lost],
        "without_exclude": [0 if window else excluded, excluded],
        "without_window": [matched - excluded, matched - excluded],
    }


def _request_fields(params):
    """Shared syntax checks. Each consumer still has to check the source and time window."""
    if not isinstance(params, dict) or params.keys() != _FIELDS:
        return False
    pod, limit = params["pod_name"], params["limit"]
    if (
        not isinstance(pod, str)
        or len(pod) > 253
        or (limit is not None and (type(limit) is not int or limit <= 0))
    ):
        return False
    for k in ("filter", "exclude_filter", "start_time", "end_time"):
        arg = params[k]
        if arg is not None and (
            not isinstance(arg, str) or len(arg) > 1024 or arg.splitlines() not in ([arg], [])
        ):
            return False
    return True


def log_parameters(sent):
    """Copy the pinned PodLoggingTool's five dict.get defaults for receipt checks.

    Never infer the source, discard extra fields, or use this copy to establish
    request equality. Each caller still has to validate its own echo and page.
    """
    if not isinstance(sent, dict):
        return None
    return {**dict.fromkeys(("start_time", "end_time", "filter", "exclude_filter", "limit")), **sent}


def _request_service(params):
    """Verify the seven-field schema and source. The caller still needs a supported time window."""
    if not _request_fields(params) or params["namespace"] != "boutique":
        return None
    pod = params["pod_name"]
    return next((s for s in SERVICES if re.fullmatch(re.escape(s) + r"(?:-[a-z0-9]+)*", pod)), None)


def _valid_window(params):
    start, end = params["start_time"], params["end_time"]
    if start or end:
        if start and re.fullmatch(r"-[1-9][0-9]{0,8}", start) and not end:
            pass
        elif _ns(start) is None or _ns(end) is None or _ns(start) >= _ns(end):
            return False
    return True


def fixed_lookback(params):
    """Candidate only. A follow-up must still verify the closed window against the actual footer."""
    start, end = params.get("start_time"), _ns(params.get("end_time"))
    if not isinstance(start, str) or not re.fullmatch(r"-[1-9][0-9]{0,4}", start):
        return False
    seconds = -int(start)
    return seconds <= 86400 and end is not None and end % NS == 0 and end > seconds * NS


def followup_service(params):
    """Allow an anchored lookback for displayed follow-ups, never for general retry/citation checks."""
    service = _request_service(params)
    return service if service and (_valid_window(params) or fixed_lookback(params)) else None


def extended_display_window(params):
    """Recognize pinned page formats requiring a full echo on the follow-up path.

    Only for row checks on follow-ups. Do not treat the seven-day tool
    default as an upper bound on the existing relative request syntax.
    """
    start, end = params.get("start_time"), params.get("end_time")
    if not end and isinstance(start, str) and re.fullmatch(r"-[1-9][0-9]{0,8}", start):
        return int(start) < -86400
    if fixed_lookback(params):
        return True
    left, right = _ns(start), _ns(end)
    return (
        left is not None
        and (end is None or (right is not None and left < right))
        and any(v and not v.endswith(("Z", "+00:00")) for v in (start, end))
    )


def _scope(params):
    if (service := _request_service(params)) and _valid_window(params):
        return service
    return None


def _count(pattern, line):
    match = re.fullmatch(pattern, line)
    if not match:
        raise ValueError("missing counter")
    return int(match[1].replace(",", ""))


def _stages(params, lines):
    take = iter(lines).__next__
    total = _count(rf"Total logs found before filtering: ({_COUNT})", take())
    include, exclude = params["filter"], params["exclude_filter"]
    window = bool(params["start_time"] or params["end_time"])
    if (include or exclude) and take() != "Filtering Applied:":
        return None
    matched, excluded = total, 0
    if include:
        if take() != f"  1. Include filter: '{include}'":
            return None
        line = take()
        matched = _count(rf"     → Matched: ({_COUNT}) logs \([0-9]{{1,3}}\.[0-9]% of total\)", line)
        percentage = matched / total * 100 if total else 0
        if not line.endswith(f"({percentage:.1f}% of total)"):
            return None
    if exclude:
        if take() != f"  2. Exclude filter: '{exclude}'":
            return None
        excluded = _count(rf"     → Excluded: ({_COUNT}) logs", take())
        if take() != "     → Remaining: 0 logs":
            return None
    if take() != ("Display: Showing all 0 filtered logs" if total else "Display: Showing all 0 logs"):
        return None
    hint = "filters" if include and total else "pod"
    if take() != (
        "Result: No logs matched your filters" if hint == "filters" else "Result: No logs found for this pod"
    ):
        return None
    identical = bool(include and include == exclude)
    ranges = bounds(
        total,
        matched,
        excluded,
        include=bool(include),
        exclude=bool(exclude),
        window=window,
        identical=identical,
    )
    return {
        "total": total,
        "matched": matched,
        "excluded": excluded,
        "outside": matched - excluded,
        "stage": "source"
        if not total
        else "include"
        if not matched
        else "exclude"
        if excluded == matched
        else "time",
        "window": window,
        "include": bool(include),
        "exclude": bool(exclude),
        "identical": identical,
        "literal_include": include == "null",
        "literal_exclude": exclude == "null",
        "hint": hint,
        "bounds": ranges,
    }


def reply_ok(message):
    """Reject explicit failures, even when the content looks like an empty success."""
    # During prefix replay the archived status is unavailable.
    return status_ok(message, message.get("status", "success"))


def _hints(params, total):
    """Only the pinned formatter's optional postscript may follow the result."""
    if params["filter"] and total:
        return [
            "⚠️  Suggestions:",
            "  - Try a broader filter pattern",
            f"  - Remove the filter to see all {total:,} available logs",
            "  - Your filter may be too specific for the log format used",
        ]
    timed = bool(params["start_time"] or params["end_time"])
    return [
        "⚠️  Possible reasons:",
        "  - Pod was not running during this time period"
        if timed
        else "  - Pod may not exist or may have been recently created",
        "  - Container might not be logging to stdout/stderr",
        "  - Logs might be going to a file instead of stdout/stderr",
        "⚠️  Try:",
        "  - Remove time range to see ALL available logs (recommended unless you need this specific timeframe)"
        if timed
        else f"  - Check if pod exists: kubectl get pods -n {params['namespace']}",
        "  - Or expand time range (e.g., last 24 hours)"
        if timed
        else f"  - Check pod events: kubectl describe pod {params['pod_name']} -n {params['namespace']}",
    ]


def parse_page(params, text):
    """Consume only an empty page with a complete, target-matched footer, after removing the tool envelope."""
    if not _scope(params):
        return None
    return _formatted_empty(params, text)


def _formatted_empty(params, text):
    """Read counters after the caller has checked its own supported window and target."""
    if not isinstance(text, str) or len(text) > 65536:
        return None
    body, footer = split_output(text.replace("\r\n", "\n"))
    if body or not footer:
        return None
    lines = [s for s in footer.splitlines() if s]
    if (
        len(lines) < 14
        or lines[-1] != _BAR
        or lines[3] != "Time Context:"
        or not (stamp := re.fullmatch(r"- Query executed at: ([0-9T:Z-]{20}) \(UTC\)", lines[4]))
        or _ns(stamp[1]) is None
        or lines[5:9]
        != [
            "Query Parameters:",
            f"- Pod: {params['pod_name']}",
            "- Namespace: boutique",
            "- Log source: Current and previous container logs",
        ]
    ):
        return None
    start, end = params["start_time"], params["end_time"]
    if start or end:
        span = f"- Log time range: {start or 'beginning'} (UTC) to {end or 'now'} (UTC)"
        if not re.fullmatch(re.escape(span) + r"(?: \([a-z0-9 ,]+\))?", lines[9]):
            return None
    elif lines[9] != "- Log time range: None (fetching logs available via `kubectl logs`)":
        return None
    # Reject repeated metadata, counters, ambiguous container labels and unknown
    # filter fallbacks. The final human-readable suggestions are not evidence.
    offset = 10
    if start and re.fullmatch(r"  Started: [a-z0-9 ]+(?: \| Ended: [a-z0-9 ]+)?", lines[offset]):
        offset += 1
    multi = lines[offset] == "- Container(s): Multiple containers"
    offset += int(multi)
    try:
        result = next(i for i, s in enumerate(lines) if s.startswith("Result:"))
        counts = _stages(params, lines[offset : result + 1])
        if not counts or lines[result + 1 : -1] not in ([], _hints(params, counts["total"])):
            return None
        return {**counts, "multiple_containers": multi}
    except (ValueError, StopIteration):
        return None


def reopen_problem(params, body):
    """Check a linked, unfiltered application query before withdrawing an exclusion.

    The caller checks the container selection, relative start, open end and
    envelope first. Recreate only the optional defaults of this read-only query.
    """
    scope = {field: params.get(field) for field in _FIELDS}
    if not _scope(scope):
        return "empty_page"
    # Older captures can represent an explicit empty result with this exact
    # sentinel. Other free text, a blank body or a partial footer is ambiguous.
    if body == "No logs":
        return None
    page = parse_page(scope, body)
    if not page:
        return "empty_page"
    return "multiple_containers" if page["multiple_containers"] else None


def _visible(content, params, cid):
    """Keep the echoes distinct from the actual query metadata."""
    if not isinstance(content, str) or len(content) > 65536:
        return None
    issue, body = unpack(content, params, cid, _TOOL, require_echo=True)
    return None if issue else parse_page(params, body)


def inspect(record, trace):
    from triage.trajectory import observation_events

    if not any(e["tool"] == _TOOL and e["status"] == "no_data" for e in trace["events"]):
        return None
    requests = {}
    events = observation_events(record, log_args=requests)
    if (
        not events
        or len(events) != len(trace["events"])
        or any(
            e[key] != cached.get(key)
            for e, cached in zip(events, trace["events"], strict=True)
            for key in ("tool", "turn", "call", "visible_from", "status")
        )
    ):
        return None
    msgs = evidence_history(record)
    if not isinstance(msgs, list) or not all(isinstance(m, dict) for m in msgs):
        return None
    replies = {m["tool_call_id"]: m for m in msgs if m.get("role") == "tool"}
    rows = []
    for event in sorted(events, key=lambda ev: (ev["visible_from"], ev["call"])):
        if event["tool"] != _TOOL or event["status"] != "no_data":
            continue
        i = event["call"]
        call = record["tool_calls"][i - 1]
        cid, result = call["tool_call_id"], call["result"]
        params = requests.get(i)
        service = _scope(params)
        if (
            not service
            or service != event.get("service")
            or not event.get("boutique")
            or params != result.get("params")
            or not _scope(result["params"])
            or result_problem(call, params, message=replies[cid])
            or replies[cid].get("name") != _TOOL
        ):
            continue
        if data := _visible(replies[cid]["content"], params, cid):
            rows.append({"call": i, "visible_from": event["visible_from"], "service": service, **data})
    return {"version": 1, "rows": rows} if rows else None


def _range(limits):
    lo, hi = limits
    return str(lo) if lo == hi else f"{lo}–{hi}"


def advice(row):
    if row["identical"]:
        if row.get("literal_include") and row.get("literal_exclude"):
            return '包含和排除条件相同，都传了字符串 "null"。命中行会被全部排除，换时间窗仍为空。先核对两项是否本想留空。'
        return "包含和排除条件完全相同，换时间窗仍为空。先核对检索意图。"
    if row["stage"] == "source":
        return "工具输入为空，先核对日志来源。"
    if row["stage"] == "include":
        return "核对是否真要查文本 null。" if row["literal_include"] else "先核对检索词和日志格式。"
    if row["stage"] == "exclude":
        return "所有命中行都被排除，先核对排除条件。"
    if row["excluded"] == 0 and row["exclude"]:
        return "排除条件没有删行。先核对时间窗和时钟。"
    return "先核对时间窗和时钟。"


def markdown(view):
    if not view:
        return ""
    lines = [
        "## 日志在哪一步归零",
        "",
        "按同一批输入计算。后三列分别只去掉一项，给出显示上限前可能剩下的行数。横线表示该项未启用。",
        "多容器查询只提供合计。实际重查时日志和相对时间窗都可能变化。",
        "",
        "| 调用 | 可见轮 | 服务 | 起始 | 包含后 | 排除掉 | 时间去掉 | 归零处 | 去包含 | 去排除 | 去时间 |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |",
    ]
    groups = {}
    for item in view["rows"]:
        cols = [
            _range(item["bounds"]["without_" + k]) if item[k] else "—"
            for k in ("include", "exclude", "window")
        ]
        scope = "（多容器）" if item["multiple_containers"] else ""
        lines.append(
            f"| #{item['call']} | {item['visible_from']} | {item['service']}{scope} | "
            f"{item['total']} | {item['matched']} | {item['excluded']} | {item['outside']} | "
            f"{_STAGE[item['stage']]} | " + " | ".join(cols) + " |"
        )
        groups.setdefault(advice(item), []).append(f"#{item['call']}")
    lines.append("")
    for text, refs in groups.items():
        lines.append("- " + "、".join(refs) + " " + text)
    return "\n".join(lines) + "\n"
