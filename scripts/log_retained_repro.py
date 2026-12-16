"""Expand a fixed, synthetic Holmes log page without fetching or parsing it again.

Private experiment helper. Use the isolated API from log_window_repro._load,
one per concurrent caller. Neither the pages nor source positions are public.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch

from triage import holmes_io, log_funnel, log_stages
from triage.log_preview import split_output
from triage.log_time import NS, timestamp_ns


def _require(ok):
    if not ok:
        raise ValueError("inconsistent synthetic log capture")


def _clock(value):
    _require(isinstance(value, datetime) and value.utcoffset() == timedelta(0))
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _bound(value):
    ns = timestamp_ns(value)
    _require(ns is not None and value.endswith(("Z", "+00:00")) and ns % NS == 0)
    return ns // 1_000_000


def _fields(rows):
    return tuple((r.timestamp_ms, r.container, r.content) for r in rows)


def _parse(api, wire, pod):
    _require(isinstance(wire, str))
    result = api._parse_kubectl_logs(None, wire)
    _require(
        result.has_multiple_containers is False
        and holmes_io.reported_error(result.error) is False
        and (
            result.return_code is None
            or type(result.return_code) is int
            and result.return_code == 0
        )
    )
    rows = tuple(result.logs)
    lines = wire.splitlines()
    _require(len(rows) == len(lines) == len({id(row) for row in rows}))
    # The pinned parser drops the Pod prefix and accepts an unknown clock.
    # Require one timed server line per parsed object, including duplicate values.
    prefix = f"[{pod}/server] "
    for line, row in zip(lines, rows, strict=True):
        _require(line.startswith(prefix))
        stamp, _, text = line[len(prefix) :].partition(" ")
        ns = timestamp_ns(stamp)
        _require(
            ns is not None
            and type(row.timestamp_ms) is int
            and row.timestamp_ms == ns // 1_000_000 > 0
            and row.container == "server"
            and text.strip()
            and row.content == text
        )
    return rows


def _page(api, original, eligible, args, bounds, now):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    applied = []

    def observe(**kwargs):
        window = api.TimeFilter(**kwargs)
        applied.append((window.start_ms, window.end_ms))
        return window

    params = api.FetchPodLogsParams(**args)
    # filter_logs sorts its list in place. Give it a fresh list of the SAME objects.
    with patch.dict(api.filter_logs.__globals__, TimeFilter=observe):
        shown, count, fallback, other, removed, excluded = api.filter_logs(
            list(original), params
        )
    positions = eligible[-args["limit"] :]
    _require(
        applied == [bounds]
        and holmes_io._same_json(
            [count, fallback, other, removed, excluded],
            [len(eligible), False, False, 0, 0],
        )
        and len(shown) == len(positions)
        and all(row is original[i - 1] for row, i in zip(shown, positions, strict=True))
    )
    body = api.format_logs(logs=shown, display_container_name=False)
    with patch.dict(api.add_metadata.__globals__, datetime=Clock):
        metadata = api.add_metadata(
            params=params,
            total_count=len(original),
            filtered_logs=shown,
            filtered_count_before_limit=count,
            used_substring_fallback=fallback,
            exclude_used_substring_fallback=other,
            removed_by_include_filter=removed,
            removed_by_exclude_filter=excluded,
            has_multiple_containers=False,
        )
    # Same join and status as fetch_pod_logs, without invoking its two fetches.
    text = "\n".join([body, *metadata] if shown else metadata)
    lines, footer = split_output(text)
    _require(
        holmes_io._same_json(params.model_dump(), args)
        and lines.splitlines() == [original[i - 1].content for i in positions]
        and footer.splitlines().count(f"- Query executed at: {_clock(now)} (UTC)") == 1
    )
    if shown:
        _require(
            log_funnel.visible_totals(args, text)
            == {
                "total": len(original),
                "shown": len(positions),
                "available": count,
                "multiple_containers": False,
            }
        )
    else:
        page = log_stages.parse_page(args, text)
        _require(
            page and page["total"] == len(original) and not page["multiple_containers"]
        )
    return (args, "success" if shown else "no_data", text), positions


def capture(
    api,
    wire,
    *,
    pod,
    start_time,
    end_time,
    limit,
    expanded_limit,
    now,
    expanded_now=None,
):
    """Return two (params, status, text) pages and their one-based positions in wire order.

    Both UTC query bounds are whole seconds. Expansion changes only the limit.
    A callable expanded_limit sees a detached first page before the second pass.
    The optional second UTC clock changes the printed execution time, never the bounds.
    """
    expanded_now = now if expanded_now is None else expanded_now
    start, end = _bound(start_time), _bound(end_time)
    _require(0 < start < end <= _bound(_clock(now)))
    _clock(expanded_now)
    _require(expanded_now >= now and type(limit) is int and limit > 0)
    args = {
        "namespace": "boutique",
        "pod_name": pod,
        "start_time": start_time,
        "end_time": end_time,
        "filter": None,
        "exclude_filter": None,
        "limit": limit,
    }
    _require(log_stages._scope(args))
    try:
        rows = _parse(api, wire, pod)
        fields = _fields(rows)
        eligible = tuple(
            i
            for i, row in sorted(
                enumerate(rows, 1), key=lambda pair: pair[1].timestamp_ms
            )
            if start <= row.timestamp_ms <= end
        )
        first, initial = _page(api, rows, eligible, args, (start, end), now)
        _require(_fields(rows) == fields)
        if callable(expanded_limit):
            expanded_limit = expanded_limit((dict(first[0]), first[1], first[2]))
        _require(type(expanded_limit) is int and expanded_limit > limit)
        expanded, later = _page(
            api,
            rows,
            eligible,
            {**args, "limit": expanded_limit},
            (start, end),
            expanded_now,
        )
        _require(_fields(rows) == fields)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid synthetic log batch or page") from exc
    return {
        "first": first,
        "expanded": expanded,
        "input_count": len(rows),
        "eligible_rows": eligible,
        "initial_rows": initial,
        "expanded_rows": later,
    }
