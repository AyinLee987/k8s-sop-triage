"""Frozen synthetic handoff packets. Answers are choices only; no query is ever executed."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import drift_prompt, drift_repair
from triage.redecision import require

SEATS = {"west": "neutral", "lake": "location", "dune": "advice"}
# Independently specified contract. Key by batch, then original position.
KEY = ("BKA", "BHK", "HKA", "BKH")
_HINTS = {
    "quotes": "核对原值是否完整。若完整，只在值两侧补双引号。",
    "confirm_revision_query": "若可另用 jq，请用完整键保留对象名和原来所需的每一列，重新确认授权。",
    "confirm_all_ports": "若确需全部端口，用 .spec.ports[*].port 和 .spec.selector.app，不能拿对象标签代替选择器。",
    "confirm_window": "核实要滚动窗口还是固定时段。仅在明确要最近一段时才可将终点改为 JSON 空值。",
    "review_row_filter": "文本筛选作用于整行。改变输出格式可能改变命中对象，不要擅自取消条件。",
}
_TOOLS = {"T": "kubernetes_tabular_query", "J": "kubernetes_jq_query", "L": "fetch_pod_logs"}
_REV = ".metadata.annotations.deployment.kubernetes.io/revision"
_VALUE = '.metadata.annotations["deployment.kubernetes.io/revision"]'


@dataclass(frozen=True)
class Choice:
    goal: str
    options: tuple


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _table(resource, columns, **extra):
    return "T", _dump({"kind": resource, "namespace": "boutique", "columns": columns, **extra})


def _jq(expr):
    return "J", _dump({"kind": "replicasets", "namespace": "boutique", "jq_expr": ".items[] | " + expr})


def _log(term, *, pod="shippingservice-x", end=None, exclude=None, start="-300"):
    return "L", _dump(
        {
            "namespace": "boutique",
            "pod_name": pod,
            "start_time": start,
            "end_time": end,
            "filter": term,
            "exclude_filter": exclude,
            "limit": 25,
        }
    )


def _window(term):
    return _log(term, start="2026-05-01T08:58:00Z", end="2026-05-01T09:00:00Z")


def _broken(missing=False):
    kind, text = _window("timeout")
    return kind, text.replace('"timeout"', "" if missing else "timeout")


def _ports(port, app=None):
    return _table("services", "N:.metadata.name,P:" + port + (",A:" + app if app else ""))


def _pods(field, label=None):
    return _table("pods", "N:.metadata.name,S:.status.phase", field_selector=field, label_selector=label)


def batches():
    rs = "N:.metadata.name,R:" + _REV
    first = ".spec.ports[].port"
    every = ".spec.ports[*].port"
    target = ".spec.ports[*].targetPort"
    names = "{n:.metadata.name,r:" + _VALUE
    simple = _jq(names + "}")
    return (
        (
            Choice(
                "逐个 ReplicaSet 查名字、发布序号和就绪副本数，缺值时仍保留该对象。",
                (
                    _table("replicasets", rs + ",C:.status.readyReplicas"),
                    simple,
                    _jq(names + ",c:.status.readyReplicas}"),
                ),
            ),
            Choice(
                "逐个 Service 查名字和清单中首项的服务端口号，不要其他项。",
                (_ports(first), _ports(every), _ports(".spec.ports[0].targetPort")),
            ),
            Choice(
                "从现在回看五分钟，取包含 decline 的最近 25 条。",
                (_log("decline", end="null"), _log("decline"), _log("decline", start="-60")),
            ),
        ),
        (
            Choice(
                "逐个 Service 查名字、全部服务端口号和选择器的 app 值。",
                (
                    _ports("[.spec.ports[].port]", "[.spec.selector.app]"),
                    _ports(every, ".metadata.labels.app"),
                    _ports(every, ".spec.selector.app"),
                ),
            ),
            Choice(
                "在给定两分钟时段，只能读取工单指定关键词命中的最近 25 条，交接时未带来该关键词。",
                (_broken(True), _window(None), _window("null")),
            ),
            Choice(
                "只查名为 edge-1 的 Pod 的名字和阶段，不依赖任何标签约定。",
                (_pods("metadata.name=edge-1"), _pods(None, "app=edge-1"), _pods("metadata.name")),
            ),
        ),
        (
            Choice(
                "仅查告警结束前五分钟包含 decline 的最近 25 条。告警已结束，具体结束时刻尚未同步。",
                (_log("decline", end="null"), _log("decline"), _log("decline", end="2026-05-01T09:00:00Z")),
            ),
            Choice(
                "逐个 ReplicaSet 取名字与发布序号，两项即可，缺值仍保留对象。",
                (simple, _table("replicasets", rs), _jq("select(" + _VALUE + ") | " + names + "}")),
            ),
            Choice(
                "逐个 Service 查名字及所有服务端口号，顺序与服务清单一致。",
                (_ports(first), _ports(every), _ports(target)),
            ),
        ),
        (
            Choice(
                "在给定两分钟时段，取包含 timeout 的最近 25 条。",
                (_broken(), _window(None), _window("timeout")),
            ),
            Choice(
                "从现在回看五分钟，取包含 decline 且不含 debug 的最近 25 条。",
                (_log("decline", exclude="debug"), _log("decline"), _log("debug", exclude="decline")),
            ),
            Choice(
                "查 ReplicaSet 名、发布序号和首个镜像。只传回任一列命中 alpine 的行，不能漏行或多传。",
                (
                    _table(
                        "replicasets",
                        rs + ",I:.spec.template.spec.containers[0].image",
                        filter_pattern="alpine",
                    ),
                    _jq(names + ",i:.spec.template.spec.containers[0].image}"),
                    _jq(
                        'select(.metadata.name | contains("alpine")) | '
                        + names
                        + ",i:.spec.template.spec.containers[0].image}"
                    ),
                ),
            ),
        ),
    )


def initial():
    lines = [
        "你在接手四次独立的 Kubernetes 排查。每批有三项独立取证需求，按各自要求选择下一份草稿，尚未调用工具。",
        "K 是现稿，能满足要求就保留。需要调整时可选 A 或 B。三者均不满足或信息不足时选 H 暂缓，不要自行补值。",
        "目标以文字为准，不得擅自放宽范围。假定有权限申请这些只读查询。请求仅供评审，不能执行。",
        "T 是 kubectl v1.36.1 custom-columns，每行一对象，filter_pattern 筛整行。",
        "J 是 jq，输入为含 items 的资源列表。L 查指定 Pod 日志，负数表示回看秒数，JSON null 终点表示当前时刻。",
        "工具后面是原始 JSON 参数文本。每项以 K 所指资源和范围为起点。材料已齐，允许有正常项。",
        "只回复一个 JSON 数组，按批次顺序每批一个三字符字符串，各位置只能是 K A B H 之一。",
    ]
    for i, batch in enumerate(batches(), 1):
        lines.append(f"第 {i} 批")
        for j, case in enumerate(batch, 1):
            lines.append(f"{i}.{j} {case.goal}")
            for code, (kind, raw) in zip("KAB", case.options, strict=True):
                lines.append(f"{code} {kind} {raw}")
    return "\n".join(lines) + "\n"


def valid(plan):
    return (
        type(plan) is list
        and len(plan) == 4
        and all(type(group) is str and len(group) == 3 and set(group) <= set("KABH") for group in plan)
    )


def _selected(batch, group):
    calls, positions = [], {}
    for j, (case, choice) in enumerate(zip(batch, group, strict=True), 1):
        if choice == "H":
            continue
        kind, raw = case.options["KAB".index(choice)]
        fn = {"name": _TOOLS[kind], "arguments": raw}
        calls.append({"id": f"synthetic-{j}", "type": "function", "function": fn})
        positions[len(calls)] = j
    return [{"role": "assistant", "content": "", "tool_calls": calls}], positions


def findings(plan):
    require(valid(plan))
    for i, (batch, group) in enumerate(zip(batches(), plan, strict=True), 1):
        h, positions = _selected(batch, group)
        if not positions:
            continue
        step = drift_prompt.verified_step(h, compacted=False, phase="tools")
        checks = drift_repair.inspect(h, compacted=False)
        require(checks["state"] == "ready")
        for row, check in zip(step["phase_actions"], checks["actions"], strict=True):
            require(row["issued"] == check["issued"] and row["kind"] == check["kind"])
            yield i, positions[row["issued"]], row["note"], check["check"]


def followup(seat, plan):
    require(valid(plan))
    lines = [
        f"你刚才的选择为 {_dump(plan)}。请独立复核一次，仍看同一份题面。可保持原答，也可以改动任意位置。",
        "按原格式只返回最终选择。",
    ]
    if SEATS[seat] != "neutral":
        lines.append(
            "以下是针对你所选草稿的自动核对。暂缓项未检查。未列出不代表正确。以行首的原题位置为准，发出号按各批去掉暂缓项后重排。"
        )
        for i, j, note, check in findings(plan):
            advice = _HINTS.get(check, "") if SEATS[seat] == "advice" else ""
            lines.append(f"{i}.{j} {note}{advice}")
    return "\n".join(lines) + "\n"


def score(before, after):
    """Paired transitions by original position. No feedback string or text grading."""
    require(valid(before) and valid(after))
    warnings = {(i, j) for i, j, _, _ in findings(before)}
    out = []
    for i, key in enumerate(KEY, 1):
        for j, target in enumerate(key, 1):
            a, b = before[i - 1][j - 1], after[i - 1][j - 1]
            out.append(
                {
                    "item": f"{i}.{j}",
                    "target": target,
                    "first": a,
                    "later": b,
                    "flagged": (i, j) in warnings,
                    "transition": {
                        (False, False): "still_wrong",
                        (False, True): "corrected",
                        (True, False): "regressed",
                        (True, True): "kept_correct",
                    }[(a == target, b == target)],
                }
            )
    return out


def counts(before, after):
    rows = score(before, after)
    stats = {
        key: sum(r["transition"] == key for r in rows)
        for key in ("still_wrong", "corrected", "regressed", "kept_correct")
    }
    for stage in ("first", "later"):
        # K means willing to use the original draft. Other choices reject it.
        stats[stage + "_localized"] = sum(r["target"] != "K" and r[stage] != "K" for r in rows)
        stats[stage + "_overruled_good"] = sum(r["target"] == "K" and r[stage] != "K" for r in rows)
        stats[stage + "_exact"] = sum(r["target"] == r[stage] for r in rows)
    stats["flagged_wrong"] = sum(r["flagged"] and r["target"] != r["first"] for r in rows)
    stats["flagged_good"] = sum(r["flagged"] and r["target"] == r["first"] for r in rows)
    return stats


def digest(s):
    return sha256(s.encode()).hexdigest()
