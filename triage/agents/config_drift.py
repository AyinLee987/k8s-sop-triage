"""Guard the narrow worker/API stream-prefix hypothesis in the baseline branch.

Compare all replicas. A manager record is an ownership clue, not a key audit
event, and matching templates do not disclose process environments.
"""

from __future__ import annotations

import re

from triage.log_time import timestamp_ns
from triage.schema import Diagnosis


def _unknown(reason):
    return {"state": "unknown", "reason": reason}


def _settled(row, count):
    return count > 0 and all(
        type(row.get(k)) is int and row[k] == count for k in ("desired", "updated", "available", "ready")
    )


def _source(workload, name, namespace, count):
    if (
        not isinstance(workload, dict)
        or "error" in workload
        or workload.get("truncated")
        or workload.get("kind") != "Deployment"
        or workload.get("name") != name
        or workload.get("namespace") != namespace
        or not _settled(workload, count)
    ):
        return False
    rows = workload.get("containers")
    return (
        isinstance(rows, list)
        and len(rows) == 1
        and isinstance(rows[0], dict)
        and rows[0].get("name") == name
        and rows[0].get("prefix_from_app_config") is True
    )


def _replicas(overview, name, owner):
    deployments = [w for w in overview["workloads"] if w["kind"] == "Deployment" and w["name"] == name]
    pods = [p for p in overview["pods"] if owner(p) == ("Deployment", name)]
    if len(deployments) != 1 or not _settled(deployments[0], len(pods)):
        return None
    clocks = {}
    for pod in pods:
        rows = pod.get("containers")
        key = pod["name"]
        if (
            key in clocks
            or pod.get("app") != name
            or pod.get("ready") is not True
            or not isinstance(rows, list)
            or len(rows) != 1
            or not isinstance(rows[0], dict)
            or rows[0].get("name") != name
            or rows[0].get("ready") is not True
            or type(rows[0].get("restarts")) is not int
            or rows[0]["restarts"] != 0
        ):
            return None
        created, started = pod.get("created"), rows[0].get("running_since")
        a, b = timestamp_ns(created), timestamp_ns(started)
        if a is None or b is None or a > b:
            return None
        clocks[key] = (created, started)
    return clocks


def review(tools, overview, app, worker, cm, baseline, owner):
    ns = overview["namespace"]
    if (
        not isinstance(cm, dict)
        or "error" in cm
        or cm.get("truncated")
        or cm.get("clipped_keys")
        or cm.get("name") != "app-config"
        or cm.get("namespace") != ns
        or not isinstance(cm.get("data"), dict)
        or not baseline.keys() <= cm["data"].keys()
    ):
        return _unknown("app-config 未完整返回，无法核对基线")
    data = cm["data"]
    changed = {key for key, value in baseline.items() if value != data[key]}
    if not changed:
        return None
    if (
        changed != {"KEY_PREFIX"}
        or not isinstance(data["KEY_PREFIX"], str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", data["KEY_PREFIX"])
    ):
        return _unknown("配置偏离基线，无法单独归因到 Redis 流前缀")
    activity = cm.get("key_prefix_activity")
    when = timestamp_ns(activity)
    if when is None:
        return _unknown("没有独立的 KEY_PREFIX 字段管理时间")
    if app["worker_consuming"] or app["log_gaps"] or app["error_lines"]:
        return _unknown("当前日志不足以支持 worker 已启动但没有消费的判断")
    api_clocks = _replicas(overview, "api", owner)
    worker_clocks = _replicas(overview, "worker", owner)
    if not api_clocks or not worker_clocks or set(app["worker_started_pods"]) != worker_clocks.keys():
        return _unknown("副本、容器时钟或 worker 启动记录不完整")
    last_api = max((pair[1] for pair in api_clocks.values()), key=timestamp_ns)
    first_worker = min((pair[0] for pair in worker_clocks.values()), key=timestamp_ns)
    if not timestamp_ns(last_api) < when < timestamp_ns(first_worker):
        return _unknown("字段活动时间未严格落在全部 API 容器启动后和全部 worker Pod 创建前")
    if not _source(worker, "worker", ns, len(worker_clocks)):
        return _unknown("无法确认 worker 的前缀配置来源")
    api = tools.get_workload("deployment", "api")
    if not _source(api, "api", ns, len(api_clocks)):
        return _unknown("无法确认 API 的前缀配置来源")
    return {
        "state": "possible",
        "change": f"KEY_PREFIX: {baseline['KEY_PREFIX']} -> {data['KEY_PREFIX']}",
        "last_api_start": last_api,
        "key_prefix_activity": activity,
        "first_worker_created": first_worker,
    }


def diagnosis(review, namespace, proposal=None):
    """Give the same bounded explanation for a rule or a matching direct J3 claim."""
    if not review or review["state"] != "possible":
        reason = review["reason"] if review else "未核实 app-config 的 KEY_PREFIX 偏差"
        return Diagnosis("undetermined", "other", "配置漂移证据不足", unknowns=[reason])
    target = {"kind": "ConfigMap", "name": "app-config", "namespace": namespace}
    if proposal is not None:
        obj = proposal.object or {}
        if (
            obj.get("namespace", namespace) != namespace
            or obj.get("name") != "app-config"
            or obj.get("kind") != "ConfigMap"
            or review["change"] not in proposal.evidence
        ):
            return Diagnosis(
                "undetermined",
                "other",
                "配置漂移判断缺少对应引用",
                unknowns=["需要同一 ConfigMap 和对应的 KEY_PREFIX 基线差异"],
            )
    return Diagnosis(
        "root_cause_found",
        "config_drift",
        "app-config 的 KEY_PREFIX 偏离基线，API 与 worker 可能使用了不同的事件流",
        target,
        [
            review["change"],
            f"API 最晚容器启动={review['last_api_start']}",
            f"KEY_PREFIX 字段活动={review['key_prefix_activity']}",
            f"worker 最早 Pod 创建={review['first_worker_created']}",
            "两个 Deployment 均引用 app-config，worker 抽样有启动记录且未见消费",
        ],
        ["无法直接核实当时的键值变更或各进程实际加载的值"],
    )
