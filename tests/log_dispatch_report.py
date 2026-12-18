"""Write a single offline HTML view of the audited log calls. Accept no external report payload."""

from __future__ import annotations

import argparse
import json
import sys
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import log_dispatch_coverage as audit
import log_optional_previews as previews

_ROOT = Path(__file__).resolve().parent
_LABELS = {
    "time": "时间解析",
    "invalid_arguments": "参数解析",
    "pod_not_found": "Pod 不存在",
    "repeat_refused": "重复调用被拒",
    "oversized": "返回过大",
    "other_error": "其他错误",
}
_HINTS = {
    None: "无提醒",
    "unquoted": "参数值缺引号",
    "missing_value": "参数缺值",
    "invalid_json": "JSON 语法错误",
    "literal_end_time": "结束时间为字符串空值",
    "literal_start_time": "起始时间为字符串空值",
    "literal_time_bounds": "起止时间为字符串空值",
    "pod_delete_event": "同名 Pod 有删除记录",
    "pod_name_gap": "Pod 名与清单不一致",
    "filter_conflict": "筛选冲突",
    "same_parameters": "同参数已有回包",
    "unchanged": "重复查询空页",
}
_STATUS = {"match": "命中", "other": "其他提醒", "none": "未命中"}
_ACTION = {"preview": "有草稿", "verify": "需核对", None: "—"}
_SOURCES = {"pilots": "试跑", "learning_and_incident": "学习"}


def _positive(value):
    if type(value) is not int or value < 1:
        raise ValueError("invalid coordinate")
    return value


def _entry(row):
    group, number = row["source"], _positive(row["trace"])
    label = _SOURCES[group]
    if group == "learning_and_incident" and number == 25:
        label = "告警"
    result = {
        "trace": f"{label} {number:02d}" if label != "告警" else "单次告警",
        "issue": _LABELS[row["issue"]],
        **{k: _positive(row[k]) for k in ("turn", "issued", "returned")},
    }
    if row["issue"] == "oversized":
        after = row["after_reply"]
        first = _positive(after["visible_from"])
        cap = _positive(after["cap"])
        if first <= result["turn"] or cap >= 10**9:
            raise ValueError("invalid receipt")
        result["after"] = (
            f"第 {first} 轮首次可见。工具报告超过 {cap:,} token 上限，没有返回日志正文。"
            "先保存原始时间范围，再分段核对或按已知请求标识筛选。不能从单次超限推算安全行数。"
        )
    elif "after_reply" in row:
        raise ValueError("unexpected receipt")
    for mode in ("default", "static"):
        hint = _HINTS[row.get(mode + "_reason")]
        prior = [_positive(v) for v in row.get(mode + "_prior", ())]
        if prior:
            if max(prior) >= row["issued"]:
                raise ValueError("future reference")
            hint += " · 依据 " + "、".join(f"#{v}" for v in prior)
        result[mode] = {
            "text": hint,
            "status": _STATUS[row[mode]],
            "action": _ACTION[row.get(mode + "_action")],
        }
    return result


def _coordinate(row):
    return (row["source"], *(_positive(row[k]) for k in ("trace", "turn", "issued")))


def _entries(failed, options):
    # Reconcile both held and ready candidates. A missing held row must
    # not silently change the population for the optional preview study.
    if options is None:
        return [_entry(row) for row in failed]
    pending = {}
    for candidate in options:
        key = _coordinate(candidate)
        if key in pending:
            raise ValueError("duplicate candidate")
        pending[key] = candidate
    entries = []
    for row in failed:
        item = _entry(row)
        entries.append(item)
        reason = row.get("static_reason")
        if reason not in previews._OPTIONS:
            continue
        candidate = pending.pop(_coordinate(row))
        choice = previews._OPTIONS[reason][0]
        issue = "time" if choice == "open_end" else "invalid_arguments"
        position = _positive(candidate["position"])
        size = _positive(candidate["batch"])
        if (
            row["issue"] != issue
            or row["static"] != "match"
            or row["static_action"] != "verify"
            or candidate["choice"] != choice
            or candidate["state"] not in ("held", "ready")
            or position > min(size, row["issued"])
        ):
            raise ValueError("inconsistent optional preview")
        held = candidate["state"] == "held"
        if "pair" in candidate:
            if not held or choice != "lookback_filter" or "literal" in candidate:
                raise ValueError("unexpected paired edit")
            field = {"filter": "包含", "exclude_filter": "排除"}[candidate["pair"]]
            item["static"]["pair"] = (
                f"同批第 {position}/{size} 项 · 给{field}条件补引号后，还需确认按最近一段时间查询"
            )
        if candidate.get("literal"):
            if not held or choice != "open_end":
                raise ValueError("unexpected filter warning")
            item["static"]["risk"] = {
                ("filter",): "包含条件只保留含 null 的行",
                ("exclude_filter",): "排除条件也会滤掉 NullPointerException",
                ("filter", "exclude_filter"): "包含和排除相同，匹配行都会被排除",
            }[tuple(candidate["literal"])]
        if held:
            continue
        change = "确认按最近一段时间查询"
        if choice == "lookback_filter":
            change = {
                "filter": "给包含条件补引号",
                "exclude_filter": "给排除条件补引号",
            }[candidate["field"]]
        item["static"]["option"] = f"同批第 {position}/{size} 项 · {change}"
    if pending:
        raise ValueError("unmatched optional preview")
    return entries


def render(report, options=None):
    rows = _entries(report["failed_calls"], options)
    overall = report["all"]
    if overall["failures"] != len(rows) or len(rows) == 0:
        raise ValueError("unexpected denominator")
    for mode in ("default", "static"):
        if overall[mode]["matching"] != sum(r[mode]["status"] == "命中" for r in rows):
            raise ValueError("inconsistent matches")
        if overall[mode]["matching_previews"] != sum(
            r[mode]["status"] == "命中" and r[mode]["action"] == "有草稿" for r in rows
        ):
            raise ValueError("inconsistent actions")
    template = (_ROOT / "log_dispatch_report.html").read_text(encoding="utf8")
    stats = {
        "logs": overall["logs"],
        "failures": overall["failures"],
        "runs": sum(r["traces"] for r in report["per_source"].values()),
        "affected": overall["traces_with_failures"],
        "success": overall["outcomes"]["success"],
        "no_data": overall["outcomes"]["no_data"],
        "on_success": overall["static"]["on_success"],
        "on_empty": overall["static"]["on_no_data"],
        **overall["evidence"],
    }
    for key, value in stats.items():
        if type(value) is not int or value < 0:
            raise ValueError("invalid metric")
        template = template.replace("{{" + key + "}}", escape(f"{value:,}"))
    if "{{" in template:
        raise ValueError("incomplete template")
    data = json.dumps(rows, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    return template.replace("/*ROWS*/", data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        options = [r for r, _, _ in previews._cases(details=True)]
        page = render(audit.run(), options)
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(page)
    except (OSError, *audit.pilots._INVALID):
        parser.exit(2, "Could not write the verified local report.\n")
