"""Compare row membership under the observed and requested millisecond windows, without a second read."""

from __future__ import annotations

import re

from triage import cart_write_filter, log_filter_counts, log_stages
from triage.log_time import timestamp_ns


def _require(ok):
    if not ok:
        raise ValueError("unverified log window comparison")


def requested(params):
    """Only compare absolute, strictly increasing, millisecond-aligned endpoints."""
    start, end = (timestamp_ns(params[k]) for k in ("start_time", "end_time"))
    if start is None or end is None or not 0 < start < end or start % 1000000 or end % 1000000:
        return None
    return start // 1000000, end // 1000000


def _record(counter, old, new, bypass):
    if old and new:
        counter["shared"] += 1
    elif old:
        counter["effective_only"] += 1
    elif new:
        counter["requested_only"] += 1
    if bypass:
        counter["effective_unverified"] += int(old)
        counter["requested_unverified"] += int(new)


def _empty():
    return dict.fromkeys(
        ("shared", "effective_only", "requested_only", "effective_unverified", "requested_unverified"), 0
    )


def _compare(logs, params, window, result):
    shown, available, removed, excluded = log_filter_counts._inputs(logs, params, window, result)
    desired = requested(params)
    _require(desired and window in (desired, tuple(t // 1000 * 1000 for t in desired)))
    value = params["filter"]
    if (
        type(value) is str
        and value == cart_write_filter.COMPLETIONS
        and params["exclude_filter"] is None
        and log_stages._scope(params) == "frontend"
    ):
        # One reviewed include pattern, compiled from the constant only. No
        # changes to generic literal handling or to what the original tool ran.
        include, exclude = re.compile(cart_write_filter.COMPLETIONS, re.IGNORECASE), None
    else:
        include, exclude = (log_filter_counts._matcher(params[k]) for k in ("filter", "exclude_filter"))
    limit = params["limit"] or len(logs)
    eligible, displayed = _empty(), _empty()
    old = new = miss = drop = 0
    last = None
    # A reverse walk counts tail ranks independently for each window, even
    # with ties or duplicate messages. No list, text or row IDs need storing.
    for row in reversed(logs):
        stamp = row.timestamp_ms
        _require((stamp is None or type(stamp) is int) and type(row.content) is str)
        _require(last is None or (stamp or 0) <= last)
        last = stamp or 0
        if include and not include.search(row.content):
            miss += 1
            continue
        if exclude and exclude.search(row.content):
            drop += 1
            continue
        before = not stamp or window[0] <= stamp <= window[1]
        after = not stamp or desired[0] <= stamp <= desired[1]
        _record(eligible, before, after, not stamp)
        _record(displayed, before and old < limit, after and new < limit, not stamp)
        if before and old < limit:
            _require(old < len(shown) and shown[-1 - old] is row)
        old += int(before)
        new += int(after)
    _require((miss, drop, old, len(shown)) == (removed, excluded, available, min(available, limit)))
    if not displayed["effective_only"] and not displayed["requested_only"]:
        effect = "limited" if eligible["effective_only"] or eligible["requested_only"] else "unchanged"
    elif not old:
        effect = "empty_to_rows"
    elif not new:
        effect = "rows_to_empty"
    elif displayed["effective_only"] == displayed["requested_only"]:
        effect = "same_size_swap"
    else:
        effect = "size_change"
    return {
        "aligned": window == desired,
        "collapsed": window[0] == window[1],
        "eligible": eligible,
        "displayed": displayed,
        "effect": effect,
    }


def observe(logs, params, window_ms, result):
    """Compare actual parsed container times only. Unsupported expressions or bounds yield no claim."""
    try:
        return _compare(logs, params, window_ms, result)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
        return None


def describe(info):
    if not info or info["aligned"]:
        return ""
    a, b = info["eligible"], info["displayed"]
    first = "实际起止时间被截成同一秒的同一时刻。" if info["collapsed"] else "实际时间边界截到了整秒。"
    parts = [first, "仅按本次取得的容器时刻比较，保持文本条件和显示上限。"]
    if info["effect"] == "same_size_swap":
        parts.append("两页行数相同，但所选的行已经改变。")
    parts.append(f"限制前仅实际窗口有 {a['effective_only']} 行，仅请求窗口有 {a['requested_only']} 行。")
    parts.append(f"按请求窗口计算，显示页会移出 {b['effective_only']} 行，移入 {b['requested_only']} 行。")
    if a["effective_unverified"]:
        parts.append(f"另有 {a['effective_unverified']} 行绕过了时间判断，不能据此确认所属时段。")
    return "".join(parts)
