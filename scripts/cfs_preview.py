"""Read-only preview of ordinary-container CFS deltas. No collection or scenario access."""

from datetime import UTC, datetime, timedelta

from scripts.paired_cfs import paired

_REASONS = {
    "not_declared": "两次清单不全",
    "unknown_instance": "缺实例身份",
    "host_unavailable": "缺节点数据",
    "ambiguous_series": "序列归属不唯一",
    "wrong_source": "节点不符",
    "no_quota_sample": "无声明的 CPU 上限且未见计数",
    "missing_metric": "计数缺失",
    "wrong_instance": "运行实例不符",
    "conflicting_cpu": "CPU 序列冲突",
    "identity_changed": "实例或配额状态改变",
    "unsafe_integer": "超出精确计数范围",
    "bad_time_unit": "时间单位或范围异常",
    "invalid_counter": "计数重复或无效",
    "series_changed": "计数序列改变",
    "missing_timestamp": "缺时间戳",
    "not_refreshed": "端点时间未递增",
    "counter_reset": "累计值回退",
    "unpaired_series": "两种计数的序列不符",
    "window_mismatch": "两种计数时间不同",
    "invalid_counts": "受限数与总数矛盾",
}


def rows(namespace, first, last):
    """Input for each endpoint is (list_pods result, {hostIP: raw cAdvisor text})."""
    return {
        (pod, name): item
        for pod, data in paired(namespace, first, last).items()
        for name, item in data["members"].items()
    }


def band(item):
    """Exploratory R113 cutoffs for analysis only. Never infer a cause or duration."""
    if "counts" not in item:
        return "missing"
    n, d = item["counts"]
    if d < 50:
        return "short"
    if 2 * n >= d:
        return "high"
    return "low" if 20 * n <= d else "middle"


def _utc(stamp):
    point = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=stamp)
    return point.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def table(observed):
    """Names and readings only. Intentionally omit host, runtime identifier and raw labels."""
    result = [
        "仅列普通容器。各行按自己的时间区间计算，周期数无法换算成请求等待时间。",
        "| Pod | 容器 | 起点 UTC | 终点 UTC | 受限周期增量/总周期增量 | 备注 |",
        "|---|---|---|---|---|---|",
    ]
    for (pod, name), item in sorted(observed.items()):
        if "counts" in item:
            n, d = item["counts"]
            start, end = _utc(item["first"][0]), _utc(item["last"][0])
            note = "未新增周期" if not d else "少于 50 周期" if d < 50 else "实测"
            cells = f"{start} | {end} | {n}/{d} | {note}"
        else:
            cells = f"— | — | — | {_REASONS[item['status']]}"
        result.append(f"| {pod} | {name} | {cells} |")
    return "\n".join(result)
