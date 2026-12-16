"""Bind an optional aggregate timing profile to an existing private sample. No request-level material."""

from __future__ import annotations

from pathlib import Path

from triage import remediate, traffic_scope, window_exposure
from triage.holmes_io import _same_json, read_response
from triage.log_time import timestamp_ns
from triage.reviewer import digest

_GROUPS = ("requests", "slow", "slow_non_error")
_TOTALS = ("requests", "slow_180ms", "slow_non_error")
_NEEDS = ("slow_needs_before", "slow_non_error_needs_before")
_FIXED = ("no_id", "no_clock", "duration_unknown")
_CLASSES = ("early", "crossing", "inside")
_FIELDS = {"slack_ns", *_GROUPS, *_NEEDS, "sum_before_min_ms"}
MAX_SIZE = 16_384


def _count(n):
    return type(n) is int and 0 <= n


def _valid(stats, data, slack):
    if (
        type(data) is not dict
        or set(data) != _FIELDS
        or not _count(data["slack_ns"])
        or data["slack_ns"] != slack
    ):
        return False
    for group, total in zip(_GROUPS, _TOTALS, strict=True):
        cells = data[group]
        if (
            type(cells) is not dict
            or set(cells) != set(window_exposure.KINDS)
            or not all(_count(v) for v in cells.values())
            or sum(cells.values()) != stats[total]
        ):
            return False
    if any(
        not data["slow_non_error"][k] <= data["slow"][k] <= data["requests"][k] for k in window_exposure.KINDS
    ):
        return False
    need, good = (data[k] for k in _NEEDS)
    limit = data["slow"]["crossing"]
    successful = data["slow_non_error"]["crossing"]
    before = data["sum_before_min_ms"]
    return (
        _count(need)
        and _count(good)
        and good <= successful
        and 0 <= need - good <= limit - successful
        and _count(before)
        and before <= data["requests"]["crossing"] * (2**63 - 1)
    )


def _differences(row, kind):
    """Partition into disjoint slow non-errors, other slow requests and fast requests."""
    n, slow, successful = (row[group][kind] for group in _GROUPS)
    return successful, slow - successful, n - slow


def _compatible(base, wider):
    for k in _FIXED:
        if _differences(base, k) != _differences(wider, k):
            return False
    # Widening the clock band can move definite cases to uncertain, but
    # cannot promote an uncertain case to a definite classification.
    for k in _CLASSES:
        if any(a < b for a, b in zip(_differences(base, k), _differences(wider, k), strict=True)):
            return False
    lost, good = (base[k] - wider[k] for k in _NEEDS)
    pre = base["sum_before_min_ms"] - wider["sum_before_min_ms"]
    min_loss = wider["requests"]["crossing"] * wider["slack_ns"] // window_exposure.MS
    return 0 <= good <= lost and pre >= min_loss


def bind(stats, view, profile):
    """Only use a sample already verified by sample_match for this exact response."""
    if (
        type(view) is not dict
        or "matrix" not in view
        or type(profile) is not dict
        or set(profile) != {"version", "nominal", "sensitivity"}
        or type(profile["version"]) is not int
        or profile["version"] != 1
        or type(stats) is not dict
        or stats.get("observation_revision") != traffic_scope.OBSERVATION_REVISION
        or not remediate.reliable_observation(stats)
        or timestamp_ns(stats.get("since")) is None
    ):
        return None
    base, wide = profile["nominal"], profile["sensitivity"]
    if (
        not _valid(stats, base, 0)
        or not _valid(stats, wide, window_exposure.TRIAL_NS)
        or not _compatible(base, wide)
    ):
        return None
    parent = {k: v for k, v in view.items() if k != "saved"}
    stamp = digest({"observation": digest(stats), "sample": digest(parent), "profile": profile})
    return {"version": 1, "binding": stamp, "profile": profile}


def ambiguous(folder):
    return folder.with_name(folder.name + ".window-ambiguous")


def _load(folder):
    source = folder / "window.json"
    if folder.is_symlink() or source.is_symlink() or not source.is_file() or source.stat().st_size > MAX_SIZE:
        return None
    return read_response(source)


def collision(folder, other):
    """Only suppress the temporal note if identical sample matches hide different request times."""
    try:
        old = _load(folder)
        return old is not None and not _same_json(old, other)
    except (OSError, ValueError, TypeError, RecursionError):
        return True


def restore(folder, stats, view):
    try:
        folder = Path(folder)
        if view.get("saved") is not True or ambiguous(folder).exists() or ambiguous(folder).is_symlink():
            return None
        raw = _load(folder)
        if raw is None:
            return None
        expected = bind(stats, view, raw.get("profile"))
        if expected and _same_json(expected, raw):
            return expected
    except (OSError, ValueError, TypeError, RecursionError, OverflowError, KeyError):
        pass
    return None


def markdown(note):
    profile = note["profile"]
    base, wide = profile["nominal"], profile["sensitivity"]
    rows = [
        "## 哪些慢请求在窗口起点前已经开始",
        "",
        "这里按前端完成行估算。请求耗时从处理开始计时，即使请求早于监控起点开始，也会按完整耗时计入原摘要。",
        "",
        "| 完成时间假设 | 跨窗 | 窗内开始 | 边界不确定 | 完成早于起点 | 跨窗慢请求 | 仅窗内不足 180 毫秒的慢请求 | 其中非错误 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for label, p in (("按日志时间", base), ("允许 ±5 毫秒", wide)):
        n = p["requests"]
        rows.append(
            f"| {label} | {n['crossing']} | {n['inside']} | {n['uncertain']} | {n['early']} | "
            f"{p['slow']['crossing']} | {p['slow_needs_before']} | {p['slow_non_error_needs_before']} |"
        )
    counts = base["requests"]
    rows.extend(
        [
            "",
            (
                f"共 {sum(counts.values())} 笔。表外另有 {counts['no_id']} 笔缺可信请求编号、{counts['no_clock']} 笔缺时间、"
                f"{counts['duration_unknown']} 笔无法核对原始整毫秒数。仍计入原监控。"
            ),
            "",
            (
                f"两种假设下，跨窗请求在起点前耗时相加的下界分别为 {base['sum_before_min_ms']} 和 "
                f"{wide['sum_before_min_ms']} 毫秒。并发时会重叠，不能当作故障时长。"
            ),
            "",
            (
                "时钟偏差和容器日志采集延迟未经实测。完成时间早于起点时应核对时钟及采集边界。"
                "这些计数不能确定排队位置或证明某个错误造成等待。原监控和评分保持不变。"
            ),
            "",
        ]
    )
    return "\n".join(rows)
