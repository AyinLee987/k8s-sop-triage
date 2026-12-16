"""Opt-in V4 learning prompt extension. No tool, second poll, or raw payload in the prompt."""

from __future__ import annotations

import hashlib
import re

from triage import (
    matched_bounds,
    observation_stats,
    remediate,
    route_snapshot,
    symptom_scope,
    traffic_scope,
)

MODE = "frontend-poll-v1"
COMPACT_MODE = "checkout-ge180-v1"
HEADER = "【同批前端请求计数】"
COMPACT_HEADER = "同批前端 HTTP 完成记录中，下单尝试耗时 ≥180 毫秒的"
_HEADERS = (HEADER, COMPACT_HEADER)
_UNAVAILABLE = "本次无法核对各路由计数，缺失值不能当成零。"
_NOTE = (
    "仅统计监控最后一次读取的前端 HTTP 完成记录，按请求号去重。{timing}"
    "加购与查看分开，未配对跳转。"
    "最短与最长为毫秒。阈值列是可重叠的请求数，只有末列同时限定耗时与状态。"
)
_COLUMNS = "方法与路径 | 总数 最短 最长 =100 >100 ≥180 ≥1000 2xx 3xx 4xx 5xx ≥180且5xx"


def _valid_compact(stats, data):
    if (
        type(data) is not dict
        or data.keys() != {"version", "slow_orders"}
        or type(data["version"]) is not int
        or data["version"] != 1
        or type(data["slow_orders"]) is not int
        or not route_snapshot.eligible(stats)
    ):
        return False
    bounds = matched_bounds.infer(stats, [])
    count = data["slow_orders"]
    return bool(
        bounds
        and bounds["low"] <= count <= bounds["high"]
        and observation_stats.consistent_slow_orders(stats, count)
        and route_snapshot.compact_bounds(stats, count)
    )


def compact(stats, snapshot):
    """Project the verified same-poll table to one field before archiving."""
    if snapshot is None or not route_snapshot.validate(stats, snapshot):
        return None
    data = {"version": 1, "slow_orders": snapshot["routes"]["POST /cart/checkout"]["ge180"]}
    return data if _valid_compact(stats, data) else None


def section(stats, snapshot, *, mode=MODE):
    """Render only known labels and validated numbers in a stable order."""
    if mode == COMPACT_MODE:
        if snapshot is None:
            return COMPACT_HEADER + "笔数无法核对，缺失值不能当成零。"
        if not _valid_compact(stats, snapshot):
            raise ValueError("invalid checkout count")
        return COMPACT_HEADER + f"共 {snapshot['slow_orders']} 笔。"
    if mode != MODE:
        raise ValueError("unknown route count mode")
    if snapshot is None:
        return HEADER + "\n" + _UNAVAILABLE
    if not route_snapshot.validate(stats, snapshot):
        raise ValueError("invalid route count summary")
    # Preserve the exact previous prompt on archived http-v3 inputs.
    timing = "摘要秒数可能只含轮询等待时间。" if stats["summary_revision"] == traffic_scope.PAGE_SUMMARY else ""
    rows = [HEADER, _NOTE.format(timing=timing), _COLUMNS]
    for route in route_snapshot.ROUTES:
        row = snapshot["routes"][route]
        values = " ".join(str(row[key]) for key in route_snapshot.FIELDS) if row["n"] else "0 笔"
        rows.append(f"{route} | {values}")
    return "\n".join(rows)


def marked(data):
    """Detect a supplied experiment even when an older index lacks its mode fields."""
    if any(k in data for k in ("route_count_mode", "route_counts", "route_counts_available")):
        return True
    if isinstance(prompt := data.get("prompt"), str) and any(h in prompt for h in _HEADERS):
        return True
    for key in ("messages", "conversation_history"):
        history = data.get(key)
        if not isinstance(history, list):
            continue
        for message in history:
            if not isinstance(message, dict):
                continue
            if message.get("role") in ("assistant", "tool"):
                break
            if message.get("role") == "user":
                content = message.get("content")
                parts = content if isinstance(content, list) else [content]
                for part in parts:
                    text = part.get("text") if isinstance(part, dict) else part
                    if isinstance(text, str) and any(h in text for h in _HEADERS):
                        return True
    return False


def _echoes(data, prompt):
    """Wrappers are allowed, but every supplied transcript must preserve the full user input."""
    expected = "\n".join(prompt.splitlines())
    for lines in symptom_scope.initial_inputs(data):
        text = "\n".join(lines)
        if sum(text.count(h) for h in _HEADERS) != 1 or text.count(symptom_scope.MARKER) != 1:
            return False
        # A prefix match would allow extra digits in the last count.
        if expected + "\n" not in text + "\n":
            return False
    return True


def valid_record(data):
    """Check the mode, stored counts, and prompt suffix. The archive is still the trust boundary."""
    if (
        not isinstance(data, dict)
        or data.get("route_count_mode") not in (MODE, COMPACT_MODE)
        or data.get("prompt_version") != "v4"
        or "route_counts" not in data
        or "route_counts_available" in data
        or not isinstance(stats := data.get("before"), dict)
        or not isinstance(prompt := data.get("prompt"), str)
        or sum(prompt.count(h) for h in _HEADERS) != 1
        or prompt.count(symptom_scope.MARKER) != 1
        or not _echoes(data, prompt)
    ):
        return False
    try:
        if stats.get("observation_revision") != traffic_scope.OBSERVATION_REVISION:
            return False
        if not remediate.consistent_observation(stats):
            return False
        summary = remediate.describe(stats, checkout=True)
        return ("监控看到的用户侧情况：" + summary + "\n\n") in prompt and prompt.endswith(
            "\n\n" + section(stats, data["route_counts"], mode=data["route_count_mode"])
        )
    except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError, AttributeError):
        return False


def observe(lc, since, *, keep_sample=False, **window):
    """Fan out the same final poll to independent consumers. Never retry an optional capture."""
    snapshot = sample = None

    def keep(stats, rows, body):
        nonlocal snapshot, sample
        try:
            candidate = route_snapshot.capture(stats, rows, body)
            if candidate is not None and route_snapshot.validate(stats, candidate):
                snapshot = candidate
        except Exception:  # noqa: BLE001 - a local summary failure cannot cause a second observation
            snapshot = None
        if keep_sample:
            from triage import sample_match

            try:
                sample = sample_match.Sample(stats, rows, body)
            except Exception:  # noqa: BLE001 - the separate review index can be unavailable independently
                sample = None

    obs = remediate.observe(lc, since, on_sample=keep, **window)
    return obs, sample, snapshot


# Digest of the repo's pinned CLI suffix after normalizing its UTC fields.
# A wrapper change requires review. Unknown text can retract a measurement.
_SUFFIX_SHA256 = "086a3b884cab49f8641143c46124a8ea1ee1c0748bbccfb79ae985714e8cc461"
_UTC = re.compile(
    r"(?<=The current UTC date and time are )[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{6})?\+00:00\. The current UTC timestamp in seconds is [0-9]{10}\."
)


def _known_suffix(text):
    if not text.strip():
        return True
    normalized, count = _UTC.subn("<utc>", text)
    return count == 1 and hashlib.sha256(normalized.encode()).hexdigest() == _SUFFIX_SHA256


def _single_question(record):
    """A follow-up can replace the first poll. Never stitch a question across messages."""
    expected = "\n".join(record["prompt"].splitlines())
    for key in ("messages", "conversation_history"):
        history = record.get(key)
        if not history:
            continue
        if not all(isinstance(item, dict) for item in history):
            return False
        roles = [item.get("role") for item in history]
        if roles.count("user") != 1:
            return False
        first = roles.index("user")
        # Later instructions can withdraw a measurement even if the
        # transcript still contains only one role spelled exactly "user".
        if any(role not in ("system", "developer") for role in roles[:first]):
            return False
        if any(role not in ("assistant", "tool") for role in roles[first + 1 :]):
            return False
        text = "\n".join(symptom_scope._user_lines({"messages": history}))
        prefix, match, suffix = text.partition(expected)
        # The pinned CLI can append instructions after the question. Do not
        # credit a second route row, correction or a competing table there.
        if not match or prefix.strip() or not _known_suffix(suffix):
            return False
    return True


def _exposed(record, stats, mode):
    """Credit counts only when confirmed in the actual initial user message of a pilot."""
    if (
        not isinstance(record, dict)
        or record.get("route_count_mode") != mode
        or record.get("record_only")
        or "observed" in record
        or not record.get("route_counts")
        or not valid_record(record)
    ):
        return None
    from triage.reviewer import digest

    if not _single_question(record) or digest(record["before"]) != digest(stats):
        return None
    line = symptom_scope.MARKER + remediate.describe(stats, checkout=True)
    if line not in symptom_scope._user_lines(record):
        return None
    return record["route_counts"]


def exposed(record, stats):
    """Return the displayed full table. A single intersection never implies other columns."""
    data = _exposed(record, stats, MODE)
    return data["routes"] if data else None


def exposed_compact(record, stats):
    """Return a confirmed nonnegative count. None means no visible count."""
    data = _exposed(record, stats, COMPACT_MODE)
    return data["slow_orders"] if data else None


def compatible(record, stats, matrix):
    """Reject contradictory private evidence. No route experiment leaves the original checks in effect."""
    if not marked(record):
        return True
    if record.get("route_counts") is None:
        from triage.reviewer import digest

        return (
            valid_record(record)
            and "observed" not in record
            and _single_question(record)
            and digest(record["before"]) == digest(stats)
        )
    from triage import checkout_cross

    if not checkout_cross.valid(matrix, stats):
        return False
    if record.get("route_count_mode") == COMPACT_MODE:
        count = exposed_compact(record, stats)
        return count is not None and route_snapshot.compact_compatible(stats, count, matrix)
    routes = exposed(record, stats)
    return routes is not None and route_snapshot.strict_compatible(stats, routes, matrix)
