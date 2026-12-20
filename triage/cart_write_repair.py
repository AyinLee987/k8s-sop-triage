"""Conditional repairs of frontend completion visibility on one immutable, already read page input."""

from __future__ import annotations

import re

from triage import (
    cart_write_filter,
    frontend_events,
    holmes_io,
    log_control,
    log_filter_counts,
    log_pages,
    log_preview,
    log_severity,
    log_source_capture,
    log_stages,
    log_window_delta,
)

FIELDS, CLEAR, OUTWARD, RAISE = 1, 2, 4, 8
ALLOWED = ((FIELDS, "fields"), (CLEAR, "clear"), (OUTWARD, "outward"), (RAISE, "limit120"))
_PATTERN = re.compile(cart_write_filter.COMPLETIONS, re.IGNORECASE)


def _require(ok):
    if not ok:
        raise ValueError("unverified cart completion selection")


def _recognized(text, source=None):
    """Count occurrences, not distinct requests. Never trust a match within nested text."""
    if not text.lstrip().startswith("{"):
        return False
    _require(not log_severity._too_deep(text))
    row = holmes_io.parse_object(text)
    if source is not None:
        _require(frontend_events.app_source(row))
        _require(row.get("namespace", "boutique") == "boutique")
        _require(all(row.get(k, source) == source for k in ("hostname", "pod", "pod_name")))
    status, elapsed = row.get("http.resp.status"), row.get("http.resp.took_ms")
    return (
        frontend_events.app_source(row)
        and row.get("message") == "request complete"
        and row.get("http.req.method") == "POST"
        and row.get("http.req.path") == "/cart"
        and type(status) is int
        and 100 <= status <= 599
        and type(elapsed) is int
        and elapsed >= 0
    )


def _scan(logs, params, window, result, *, synthetic_pod=False):
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    desired = log_window_delta.requested(params)
    _require(desired and window in (desired, tuple(t // 1000 * 1000 for t in desired)))
    _require(
        log_stages._scope(params) == "frontend"
        and log_control._identified(params["namespace"], params["pod_name"], "frontend")
    )
    _require(len(logs) <= log_severity._MAX_ROWS and len({id(row) for row in logs}) == len(logs))
    # Only change the time when the tool really truncated a requested tail.
    outer = window[0], ((desired[1] + 999) // 1000) * 1000
    template = params["filter"] == cart_write_filter.COMPLETIONS
    include = _PATTERN if template else log_filter_counts._matcher(params["filter"])
    exclude = log_filter_counts._matcher(params["exclude_filter"])
    limit = params["limit"]
    allowed = (
        (0 if template else FIELDS)
        | (CLEAR if exclude else 0)
        | (OUTWARD if window[1] < desired[1] else 0)
        | (RAISE if limit and limit < 120 else 0)
    )
    metrics = dict.fromkeys(("included", "blocked", "late", "template", "later_template", "later_blocked"), 0)
    targets = set()
    rows = []
    chars = last = miss = drop = 0
    for i, row in enumerate(logs):
        t, text = row.timestamp_ms, row.content
        _require(
            type(t) is int
            and t > 0
            and last <= t
            and type(text) is str
            and 0 < len(text) <= log_severity._MAX_LINE
        )
        last = t
        chars += len(text)
        _require(chars <= log_severity._MAX_CHARS and text.splitlines() == [text])
        current = not include or bool(include.search(text))
        rejected = bool(exclude and exclude.search(text))
        miss += int(not current)
        drop += int(current and rejected)
        # Hidden and out-of-window rows must also agree with the reader's target.
        recognized = _recognized(text, None if synthetic_pod else params["pod_name"])
        if not outer[0] <= t <= outer[1]:
            continue
        # Template matching can remove *and* add rows. Retain every matching
        # non-target for tail competition, including rows outside the intent.
        field_hit = bool(_PATTERN.search(text))
        if desired[0] <= t <= desired[1] and recognized:
            targets.add(i)
            metrics["included"] += int(current)
            metrics["blocked"] += int(rejected)
            metrics["late"] += int(t > window[1])
            metrics["template"] += int(field_hit)
        if t > desired[1] and field_hit:
            metrics["later_template"] += 1
            metrics["later_blocked"] += int(rejected)
        if current or field_hit:
            needed = (
                (0 if current else FIELDS) | (CLEAR if rejected else 0) | (OUTWARD if t > window[1] else 0)
            )
            forbidden = 0 if field_hit else FIELDS
            rows.append((i, needed, forbidden))
    _require((miss, drop) == (removed, excluded))
    selections = {}
    for mask in range(16):
        if mask & ~allowed:
            continue
        eligible = [i for i, needed, forbidden in rows if needed & mask == needed and not forbidden & mask]
        cap = 120 if mask & RAISE else limit
        suffix = eligible[-cap:] if cap else eligible
        if not mask:
            _require(len(eligible) == available and len(shown) == len(suffix))
            _require(all(logs[i] is item for i, item in zip(suffix, shown, strict=True)))
        selections[mask] = suffix
    return targets, selections, metrics


def _table(logs, params, window, result, *, synthetic_pod=False):
    targets, selections, _ = _scan(logs, params, window, result, synthetic_pod=synthetic_pod)
    return targets, selections


def _summary(targets, selections, *, keep_first=False):
    baseline = set(selections[0])
    plans = []
    if not targets:
        state = "unobserved"
    elif targets <= baseline:
        state = "covered"
    else:
        needed = targets - baseline if keep_first else targets
        successful = [k for k, v in selections.items() if needed.issubset(v)]
        state = "recoverable" if successful else "insufficient"
        for mask in sorted(successful, key=lambda m: (m.bit_count(), m)):
            if any(other != mask and other & mask == other for other in successful):
                continue
            after = set(selections[mask])
            plans.append(
                {
                    "changes": [label for bit, label in ALLOWED if bit & mask],
                    "shown": len(after),
                    "other_lost": len(baseline - after - targets),
                    **({"kept_from_first": len((baseline - after) & targets)} if keep_first else {}),
                    "other_added": len(after - baseline - targets),
                }
            )
    return {"state": state, "recognized": len(targets), "visible": len(targets & baseline), "plans": plans}


def analyze(logs, params, window, result):
    """Caller supplies the known original input and validated source. Return aggregates only."""
    return _summary(*_table(logs, params, window, result))


def measure(logs, params, window, result, reads, *, cart_rows=None):
    """Only the parser's full kubectl prefix can bind a row to this specific pod."""
    data = log_source_capture.measure(logs, params, window, result, reads, with_window=False)
    expected = params["pod_name"] + "/server"
    _require(all(row.container == expected for row in logs))
    targets, selections, metrics = _scan(logs, params, window, result)
    if cart_rows is not None:
        from triage import cart_read_pair

        cart_read_pair._capture(cart_rows, logs, params, targets, selections[0])
    data["outcome"] = {
        **_summary(targets, selections),
        "stages": metrics,
        "supplements": _summary(targets, selections, keep_first=True)["plans"],
    }
    return data


def finish(data, params, text):
    """Validate the unaltered response. Do not propagate digests, timestamps or individual rows."""
    log_source_capture.finish(data, params, text)
    _require(log_control._source_labels(text, params["namespace"], params["pod_name"]))
    _, footer = log_preview.split_output(text)
    _require(footer and log_pages._time_bounds(params, footer, require_closed=True))
    return {"check": "cart_completions", **data["outcome"]}


_NAMES = {
    "fields": "将包含条件换为加购字段模板",
    "clear": "清空排除条件",
    "outward": "向外取整到秒",
    "limit120": "上限提高到 120",
}


def describe(info):
    """Local review only. Never claim a future query will see the same rows."""
    parts = ["仅核对本次已读行，按原请求窗内的容器时刻识别加购完成行，含失败。"]
    for name, label in (("current", "当前容器"), ("previous", "前一容器")):
        if info[name] == "failed":
            parts.append(label + "读取失败，缺失内容未知。")
    if info["state"] == "unobserved":
        parts.append("本批未识别到目标行，无法据此排除加购。")
    else:
        parts.append(f"原查询展示 {info['visible']}/{info['recognized']} 行。")
        if info["state"] == "insufficient":
            parts.append("仅靠新页时，限定改法均不能显示全部目标。")
        if info["plans"]:
            parts.append("同批重筛、单页取全可选以下任一组。")
            for i, plan in enumerate(info["plans"], 1):
                names = "、".join(_NAMES[k] for k in plan["changes"])
                parts.append(
                    f"（{i}）{names}，共显示 {plan['shown']} 行，其他行移出 {plan['other_lost']}、新增 {plan['other_added']}。"
                )
        for plan in info.get("supplements", ()):
            if not plan["kept_from_first"]:
                continue  # Already covered above by a complete replacement page.
            names = "、".join(_NAMES[k] for k in plan["changes"])
            parts.append(
                f"同批保留首查独有的 {plan['kept_from_first']} 条目标行，还可选{names}。"
                f"新页展示 {plan['shown']} 行，其他行移出 {plan['other_lost']}、新增 {plan['other_added']}。"
            )
    parts.append("行数不代表请求次数或留存完整性。重新查询仍需核对原时段和实际回包。")
    return "".join(parts)


def stage_note(info):
    """Show independent predicate counts without the query matrix, plans, statuses or IDs."""
    c = info["stages"]
    parts = ["仅限本次读到的日志。按原请求时段和容器时刻核对加购完成行。"]
    for name, label in (("current", "当前容器"), ("previous", "前一容器")):
        if info[name] == "failed":
            parts.append(label + "读取失败，缺失内容未知。")
    parts.append(
        f"筛选前识别 {info['recognized']} 行，原页展示 {info['visible']} 行。"
        f"分别检查这些目标，{c['included']} 行通过原包含条件，{c['blocked']} 行命中排除，"
        f"{c['late']} 行晚于实际筛选终点，{c['template']} 行匹配加购字段模板。各数可重叠。"
        f"原请求结束后至向上取整秒的边界，另有 {c['later_template']} 行匹配模板，"
        f"其中 {c['later_blocked']} 行命中原排除。"
        "行数不能证明请求次数或日志留存完整。"
    )
    return "".join(parts)
