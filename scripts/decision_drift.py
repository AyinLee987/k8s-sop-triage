"""Locate first supported decision contradictions in local, uncompressed Holmes prefixes."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from scripts import dispatch_review, drift_positions, drift_receipts
from triage import (
    decision_columns,
    decision_drift,
    decision_filters,
    decision_log_scope,
    decision_log_time,
    decision_terminal,
    decision_windows,
    holmes_io,
)
from triage.redecision import digest

_require = dispatch_review._require


def _visible_checks(report, turn):
    """Project the finished log timeline onto one decision; never disclose a future receipt."""
    for item in report.get("filter_checks", ()):
        if item["visible_from"] > turn:
            continue
        later = []
        sent, seen = set(), set()
        for query in item["later"]:
            if query["turn"] > turn:
                continue
            row = dict(query)
            sent.add(row["issued"])
            if "page" in row:
                if row["page"]["visible_from"] <= turn:
                    seen.add(row["issued"])
                else:
                    del row["page"]
            later.append(row)
        yield {
            **item,
            "later": later,
            "first_query": [n for n in item["first_query"] if n in sent],
            "first_rows": [n for n in item["first_rows"] if n in seen],
            "first_match": [n for n in item["first_match"] if n in seen],
        }


def _check_steps(messages, report, *, followup=False):
    """Independently truncate the timeline and retain ties including source coordinates."""
    seen, gaps, syntax, status_pages = [], [], [], []
    port_checks, time_checks, column_checks, selector_checks = [], [], [], []
    metadata_checks, address_checks, column_losses, endpoint_changes = [], [], [], []
    container_checks = []
    address_drafts = {}
    column_changes = []
    if followup:
        from scripts import (
            drift_first_followup,
            drift_metadata_first,
            drift_table_sources,
        )

        # Filled by replaying only the decisions reached so far.
        visible_checks = {
            "metadata_checks": metadata_checks,
            "time_checks": time_checks,
            "container_checks": container_checks,
            "selector_checks": selector_checks,
        }
    verified = decision_drift.verified_actions(report)
    observed_first = []
    for i, msg in enumerate(messages):
        if msg["role"] == "assistant":
            step = decision_drift.pending(messages[: i + 1], compacted=False)
            _require(step is not None)
            observed_first = decision_drift._advance_verified(observed_first, step)
            visible = [v for v in verified if v["verified_from"] <= step["turn"]]
            tied = [v for v in visible if v["turn"] == visible[0]["turn"]]
            _require(holmes_io._same_json(observed_first, tied))
            for key in ("terminal", "answer_evidence", "exclusion_log_checks"):
                expected = report.get(key) if i == len(messages) - 1 else None
                _require(holmes_io._same_json(step.get(key), expected))
            _require(
                holmes_io._same_json(
                    step.get("filter_updates", []), drift_receipts.filter_updates(report, step["turn"])
                )
            )
            for page in step.get("status_pages", []):
                _require(holmes_io._same_json(page["visible_from"], step["turn"]))
                status_pages.append(page)
            for check in step.get("metadata_checks", ()):
                _require(
                    holmes_io._same_json(check["turn"], step["turn"])
                    and "visible_from" not in check
                    and "page" not in check
                )
                metadata_checks.append(check)
            for check in step.get("selector_checks", ()):
                _require(holmes_io._same_json(check.get("visible_from", check["turn"]), step["turn"]))
                selector_checks.append(check)
            for check in step.get("column_checks", ()):
                _require(holmes_io._same_json(check.get("visible_from", check["turn"]), step["turn"]))
                column_checks.append(check)
            for check in step.get("container_checks", ()):
                _require(holmes_io._same_json(check["visible_from"], step["turn"]))
                container_checks.append(check)
            if followup and any(
                q["function"]["name"] == "kubernetes_tabular_query" for q in msg.get("tool_calls") or ()
            ):
                receipts = {(r["turn"], r["issued"]): r for r in column_checks if r["stage"] == "reply"}
                if receipts:
                    column_changes.extend(drift_table_sources._at_draft(messages[: i + 1], receipts))
            for check in step.get("time_checks", ()):
                _require(holmes_io._same_json(check.get("visible_from", check["turn"]), step["turn"]))
                time_checks.append(check)
            if followup:
                issued_queries = drift_metadata_first.queries(messages[: i + 1], metadata_checks)
                recorded_queries = report.get("metadata_queries", [])
                expected_queries = list(drift_metadata_first.through(recorded_queries, step["turn"]))
                _require(holmes_io._same_json(issued_queries, expected_queries))
                if step["turn"] == report["turns"]:
                    _require(holmes_io._same_json(issued_queries, recorded_queries))
                for field, actual in drift_first_followup.trace_pages(messages[: i + 1], visible_checks):
                    pages = report.get(field, [])
                    visible_pages = [p for p in pages if p["visible_from"] <= step["turn"]]
                    _require(holmes_io._same_json(actual, visible_pages))
                    if step["turn"] == report["turns"]:
                        _require(holmes_io._same_json(actual, pages))
            for entry in step.get("address_checks", ()):
                n = entry["issued"]
                if entry["stage"] == "draft":
                    _require(n not in address_drafts and entry["turn"] == step["turn"])
                    _require("state" not in entry and "visible_from" not in entry)
                    address_drafts[n] = entry["turn"]
                else:
                    _require(entry["stage"] == "reply" and entry["state"] in {"exact", "untested_address"})
                    _require(
                        address_drafts.pop(n, None) == entry["turn"] < entry["visible_from"] == step["turn"]
                    )
                address_checks.append(entry)
            for record in step.get("port_checks", []):
                _require(holmes_io._same_json(record.get("visible_from", record["turn"]), step["turn"]))
                port_checks.append(record)
            seen.extend(step["events"])
            gaps.extend(step["gaps"])
            column_losses.extend(step.get("column_losses", ()))
            endpoint_changes.extend(step.get("endpoint_changes", ()))
            syntax.extend(step["syntax"])
            observed = decision_filters.collect(messages[: i + 1], seen)
            _require(holmes_io._same_json(observed, list(_visible_checks(report, step["turn"]))))
    for key, rows in (("events", seen), ("gaps", gaps), ("syntax", syntax)):
        _require(holmes_io._same_json(rows, report[key]))
    combined = sorted([*syntax, *seen], key=lambda x: (x["turn"], x["issued"] or 0))
    for key, rows in (("first_issue", combined), ("first", seen)):
        earliest = [e for e in rows if e["turn"] == rows[0]["turn"]]
        _require(holmes_io._same_json(earliest, report[key]))
    _require(holmes_io._same_json(time_checks, report.get("time_checks", [])))
    if time_checks:
        extended = sorted(
            combined + decision_log_time.actions(time_checks), key=lambda e: (e["turn"], e["issued"] or 0)
        )
        first = [e for e in extended if e["turn"] == extended[0]["turn"]]
        _require(holmes_io._same_json(first, report.get("first_with_time")))
    else:
        _require("first_with_time" not in report)
    _require(holmes_io._same_json(column_checks, report.get("column_checks", [])))
    _require(holmes_io._same_json(container_checks, report.get("container_checks", [])))
    if followup:
        _require(holmes_io._same_json(column_changes, report.get("column_changes", [])))
    _require(holmes_io._same_json(column_losses, report.get("column_losses", [])))
    _require(holmes_io._same_json(endpoint_changes, report.get("endpoint_changes", [])))
    _require(holmes_io._same_json(selector_checks, report.get("selector_checks", [])))
    _require(holmes_io._same_json(metadata_checks, report.get("metadata_checks", [])))
    if column_checks or selector_checks or metadata_checks:
        by_call = {}
        for check in column_checks + selector_checks:
            if check["stage"] != "draft":
                continue
            key = check["turn"], check["issued"]
            if key in by_call:
                _require("problems" in by_call[key] and "selector" in check)
                by_call[key]["selector"] = check["selector"]
            else:
                by_call[key] = {k: v for k, v in check.items() if k != "stage"}
        for check in metadata_checks:
            key = check["turn"], check["issued"]
            _require("metadata" not in by_call.get(key, {}))
            if key in by_call:
                by_call[key]["metadata"] = check["metadata"]
            else:
                by_call[key] = check.copy()
        added = list(by_call.values())
        _require(added)
        order = sorted(
            combined + decision_log_time.actions(time_checks) + added,
            key=lambda e: (e["turn"], e["issued"] or 0),
        )
        _require(
            holmes_io._same_json(
                [e for e in order if e["turn"] == order[0]["turn"]], report.get("first_action")
            )
        )
    else:
        _require("first_action" not in report)
    _require(holmes_io._same_json(port_checks, report.get("port_checks", [])))
    _require(holmes_io._same_json(address_checks, report.get("address_checks", [])))
    _require(holmes_io._same_json(status_pages, report.get("status_pages", [])))
    _require(holmes_io._same_json(observed, report.get("filter_checks", [])))
    drift_receipts.check(messages, report)


def _through(messages, turn):
    """Stop at the requested assistant draft, before any of its own replies."""
    _require(type(messages) in (list, tuple))
    n = 0
    for index, message in enumerate(messages):
        _require(type(message) is dict)
        if message.get("role") == "assistant":
            n += 1
            if n == turn:
                return messages[: index + 1]
    raise ValueError("requested decision is unavailable")


def _time_summary(runs):
    selected = [row for row in runs if row.get("time_checks")]
    if not selected:
        return {}
    drafts = [item for row in selected for item in decision_log_time.actions(row["time_checks"])]
    existing = sum(bool(r["first_issue"]) for r in runs)
    new_runs = sum(not r["first_issue"] for r in selected)
    return {
        "time_scope": {
            "drafts": len(drafts),
            "matching_diagnostics": sum(
                r["stage"] == "reply" for row in selected for r in row["time_checks"]
            ),
            "repeated": sum(bool(d["prior"]) for d in drafts),
            "additional_runs": new_runs,
            "earlier_runs": sum(
                bool(r["first_issue"]) and r["first_with_time"][0]["turn"] < r["first_issue"][0]["turn"]
                for r in selected
            ),
            "with_issue_including_time": existing + new_runs,
        }
    }


def _column_summary(runs):
    selected = [r for r in runs if r.get("column_checks")]
    if not selected:
        return {}
    drafts = [d for r in selected for d in decision_drift.column_actions(r)]
    gains = Counter()
    for row in selected:
        previous = row.get("first_with_time", row["first_issue"])
        first_column_turn = decision_drift.column_actions(row)[0]["turn"]
        if not previous:
            gains["additional"] += 1
        elif first_column_turn < previous[0]["turn"]:
            gains["earlier"] += 1
        elif first_column_turn == previous[0]["turn"]:
            gains["tied"] += 1
    return {
        "column_scope": {
            "drafts": len(drafts),
            "columns": sum(len(d["problems"]) for d in drafts),
            "matching_diagnostics": sum(c["stage"] == "reply" for r in selected for c in r["column_checks"]),
            "additional_runs": gains["additional"],
            "earlier_runs": gains["earlier"],
            "tied_runs": gains["tied"],
            "with_issue_including_columns": sum(
                bool(r.get("column_checks") or r.get("first_with_time") or r["first_issue"]) for r in runs
            ),
        }
    }


def _action_summary(runs):
    selected = [r for r in runs if r.get("selector_checks")]
    if not selected and not any(r.get("metadata_checks") for r in runs):
        return {}
    counts = Counter()
    for row in selected:
        previous = row.get("first_with_time", row["first_issue"]) + decision_drift.column_actions(row)
        drafts = [e for e in row["selector_checks"] if e["stage"] == "draft"]
        counts["selector_drafts"] += len(drafts)
        counts["matching_diagnostics"] += len(row["selector_checks"]) - len(drafts)
        if not previous:
            counts["additional_runs"] += 1
        elif drafts[0]["turn"] < min(e["turn"] for e in previous):
            counts["earlier_runs"] += 1
    locations = [decision_drift.actions(r) for r in runs]
    return {
        "action_scope": {
            "runs": sum(bool(items) for items in locations),
            "turns": sum(len({d["turn"] for d in items}) for items in locations),
            "actions": sum(map(len, locations)),
            **{
                k: counts[k]
                for k in ("selector_drafts", "matching_diagnostics", "additional_runs", "earlier_runs")
            },
        }
    }


def _address_summary(runs):
    counts = Counter(drafts=0, exact=0, untested_address=0, overlap=0, additional_runs=0, confirmed_runs=0)
    for row in runs:
        checks = row.get("address_checks", ())
        if not checks:
            continue
        counts.update(item.get("state", "drafts") for item in checks)
        confirmed = {item["issued"] for item in checks if item.get("state") == "exact"}
        if confirmed:
            prior = {e["issued"] for e in decision_drift.actions(row) if decision_drift.locally_checkable(e)}
            counts["overlap"] += len(confirmed & prior)
            counts["confirmed_runs"] += 1
            counts["additional_runs"] += int(not prior)
    return {"address_scope": dict(counts)} if counts["drafts"] else {}


def _metadata_summary(runs):
    counts = Counter()
    for row in runs:
        checks = row.get("metadata_checks", ())
        if not checks:
            continue
        counts["drafts"] += len(checks)
        counts.update(p["map"] for check in checks for p in check["metadata"])
        previous = decision_drift.actions({**row, "metadata_checks": []})
        if not previous:
            counts["additional_runs"] += 1
        elif checks[0]["turn"] < previous[0]["turn"]:
            counts["earlier_runs"] += 1
        elif checks[0]["turn"] == previous[0]["turn"]:
            counts["tied_runs"] += 1
    if not counts:
        return {}
    return {
        "metadata_scope": {
            k: counts[k]
            for k in ("drafts", "annotations", "labels", "additional_runs", "earlier_runs", "tied_runs")
        }
    }


def _finding_summary(runs):
    """Count both classes independently, retaining ties and shared investigations."""
    groups = {"local": Counter(), "review": Counter()}
    first_changes = 0
    for row in runs:
        actions = decision_drift.actions(row)
        local = [a for a in actions if decision_drift.locally_checkable(a)]
        review = [a for a in actions if not decision_drift.locally_checkable(a)]
        for name, items in (("local", local), ("review", review)):
            groups[name].update(
                actions=len(items),
                turns=len({a["turn"] for a in items}),
                runs=int(bool(items)),
            )
        first_changes += int(bool(actions) and (not local or local[0]["turn"] != actions[0]["turn"]))
    if not groups["review"]["actions"]:
        return {}
    return {"finding_scope": {**groups, "changed_first_turn_runs": first_changes}}


def _window_summary(runs):
    def counts(key):
        return {
            "runs": sum(bool(r.get(key)) for r in runs),
            "calls": sum(len(r.get(key, ())) for r in runs),
            "turns": sum(len({w["turn"] for w in r.get(key, ())}) for r in runs),
        }

    result = {
        "upstream_sha": decision_windows.log_precision.SHA,
        "alternative": decision_windows.log_precision.MODE,
        **counts("window_checks"),
    }
    tail = counts("window_tail_checks")
    if tail["calls"]:
        pages = [w.get("page") for r in runs for w in r.get("window_tail_checks", ())]
        result["tail"] = {
            **tail,
            "nonempty": sum(bool(p and p["shown"]) for p in pages),
            "empty": sum(bool(p and not p["shown"]) for p in pages),
            "unverified": pages.count(None),
        }
    return result


def collect(args):
    runs = []
    mapped = getattr(args, "archive_map", False)
    _require(not (mapped and args.stdin))
    through = getattr(args, "through_turn", None)
    if through is not None:
        _require(type(through) is int and through > 0 and not mapped and not getattr(args, "learn", False))
    fingerprints = {}
    for label, data in dispatch_review._inputs(args):
        if args.stdin:
            _require(type(data) is dict and data.keys() == {"messages", "compacted"})
            _require(data["compacted"] is False)
            data = data["messages"]
        if through is not None:
            data = _through(data, through)
        report = decision_drift.locate(data, compacted=False)
        _require(report is not None)
        if through is not None:
            _require(report["turns"] == through)
        if getattr(args, "compare_windows", False):
            rows = decision_windows.timeline(data)
            if args.verify:
                for turn in range(1, report["turns"] + 1):
                    prefix = decision_windows.timeline(_through(data, turn))
                    _require(holmes_io._same_json(prefix, decision_windows.through(rows, turn)))
            disjoint, tails = decision_windows.partition(rows)
            if disjoint:
                report["window_checks"] = disjoint
            if tails:
                report["window_tail_checks"] = tails
        if getattr(args, "trace_evidence", False):
            from scripts import drift_evidence_trace

            report["evidence_trace"] = drift_evidence_trace.trace(data, report)
        if getattr(args, "followup", False):
            from scripts import (
                drift_first_followup,
                drift_metadata_first,
                drift_table_sources,
            )

            if queries := drift_metadata_first.queries(data, report.get("metadata_checks", ())):
                report["metadata_queries"] = queries
            for field, pages in drift_first_followup.trace_pages(data, report):
                if pages:
                    report[field] = pages
            if changes := drift_table_sources.changes(data, report):
                report["column_changes"] = changes
        if args.verify:
            _check_steps(data, report, followup=getattr(args, "followup", False))
        if getattr(args, "evidence_history", False):
            from scripts import drift_evidence_history

            report["evidence_history"] = drift_evidence_history.trace(data, report)
        runs.append({"run": label, **report})
        if mapped:
            fingerprints[label] = digest(data)
    _require(runs)
    events = [event for row in runs for event in row["events"]]
    errors = [e for r in runs for e in r["errors"]]
    summary = {
        "runs": len(runs),
        "turns": sum(r["turns"] for r in runs),
        "calls": sum(r["calls"] for r in runs),
        "with_tool_error": sum(bool(r["first_error"]) for r in runs),
        "with_preview": sum(bool(r["first_preview"]) for r in runs),
        "with_conflict": sum(bool(r["first"]) for r in runs),
        "conflict_without_tool_error": sum(bool(r["first"] and not r["errors"]) for r in runs),
        "tool_error_without_conflict": sum(bool(r["errors"] and not r["first"]) for r in runs),
        "events": dict(sorted(Counter(e["kind"] for e in events).items())),
        "errors": len(errors),
        "followup": dict(
            sorted(Counter(e.get("followup", {}).get("state", "unknown") for e in errors).items())
        ),
    }
    terminal = Counter(r["terminal"]["kind"] for r in runs if "terminal" in r)
    if terminal:
        summary["terminal"] = dict(sorted(terminal.items()))
    issues = {
        "with_issue": sum(bool(r["first_issue"]) for r in runs),
        "invalid_arguments": sum(len(r["syntax"]) for r in runs),
        "syntax_only": sum(bool(r["syntax"] and not r["first"]) for r in runs),
        "syntax_earlier": sum(
            bool(r["first"] and r["first_issue"][0]["turn"] < r["first"][0]["turn"]) for r in runs
        ),
    }
    return {
        "version": 1,
        "checked_prefixes": args.verify,
        **_time_summary(runs),
        **_column_summary(runs),
        **_action_summary(runs),
        **_metadata_summary(runs),
        **_address_summary(runs),
        **_finding_summary(runs),
        **({"window_comparison": _window_summary(runs)} if getattr(args, "compare_windows", False) else {}),
        **({"through_turn": through} if through is not None else {}),
        **({"archive_comparison": drift_positions.attach(runs, fingerprints)} if mapped else {}),
        "summary": summary,
        "issues": issues,
        "records": runs,
    }


_ENDPOINT_FIELDS = {
    "addresses": "地址",
    "port_record": "端口记录",
    "port_number": "端口号",
    "port_name": "端口名称",
    "protocol": "传输协议",
    "app_protocol": "应用协议",
}


def _field_names(keys):
    return "、".join(_ENDPOINT_FIELDS[key] for key in keys)


def _gap_note(gap, losses):
    note = f"- 第 {gap['turn']} 轮 #{gap['issued']} 相比 {_calls(gap['prior'])} 少查了字段。"
    loss = losses.get(gap["issued"])
    if loss and loss["turn"] == gap["turn"] and gap["prior"] == [loss["prior_issued"]]:
        if "omitted_nested_ports" in loss:
            targets = _field_names(loss["omitted_nested_ports"])
            return (
                f"- 第 {gap['turn']} 轮 #{gap['issued']} 改为直接读取地址，不再取 .ip。"
                f"原请求 #{loss['prior_issued']} 在端点下查{targets}，这条请求未查。"
                "如仍需核对，请查看所属切片的端口。"
            )
        fields = {
            "service_columns": ("Service 端口号", "选择器的 app 值"),
            "service_label": ("切片的服务标签",),
            "container_index": ("第二个普通容器的镜像",),
        }[loss["issue"]]
        omitted = "、".join(f"第 {n} 列（{name}）" for n, name in zip(loss["columns"], fields, strict=True))
        note += f"本次删去了原表{omitted}。"
        if loss["text_filter"]:
            note += "文本筛选作用于整行，删列可能改变匹配的对象。"
        return note + "若在分步核查，请确认其他查询能否补齐。"
    return note + "可能在分步核查，仅提示检查是否补齐。"


def _calls(numbers):
    return "、".join(f"#{n}" for n in numbers)


_ERROR_NAMES = {
    "log_unquoted": "日志参数缺少引号",
    "log_missing_value": "日志参数缺值",
    "query_unquoted": "查询参数缺少引号",
    "columns": "表格列错误",
    "selector": "筛选条件错误",
    "jq_index": "jq 取值类型错误",
    "jq_iterate": "jq 遍历空值",
    "jq_syntax": "jq 语法错误",
}


def _scope_evidence(event, source):
    _require(
        source["turn"] == event["turn"]
        and source["field"] == event["field"]
        and [source["issued"]] == event["prior"]
        and source["visible_from"] == event["source_visible"]
    )
    lines = source["completion_lines"]
    text = f"#{source['issued']} 的日志从第 {source['visible_from']} 轮起可见。"
    if source["kind"] == "card_rejection":
        text += f"第 {source['error_line']} 行拒卡和第 {lines[0]} 行下单 500 属于同一请求。"
    else:
        _require(source["kind"] == "http_500_burst")
        if lines[-1] - lines[0] + 1 == len(lines):
            position = f"第 {lines[0]} 至 {lines[-1]} 行"
        elif len(lines) <= 6:
            position = "第 " + "、".join(map(str, lines)) + " 行"
        else:
            position = f"从第 {lines[0]} 行起"
        text += f"{position}有 {len(lines)} 笔 GET /cart 返回 500。"
        if source["unpaired"]:
            text += f"本页有 {source['unpaired']} 笔未匹配到同一请求更早的错误行。"
        text += "完成行本身不能确定故障服务。"
    if source["omitted"]:
        text += f"另有 {source['omitted']} 行未展示。"
    return (
        text + f"初始监控有 {source['slow']} 个慢请求、{source['http_5xx']} 个 5xx，"
        f"至少 {source['slow_without_http_5xx_min']} 个慢请求未返回 5xx。"
    )


def _describe(e, arrivals, source=None):
    step = f"第 {e['turn']} 轮"
    if e["issued"] is None:
        step += f"提交 {e['field']}"
    else:
        step += f" 发出 #{e['issued']}"
    if "metadata" in e:
        names = {"annotations": "注解", "labels": "标签"}
        columns = "、".join(f"第 {p['column']} 列的{names[p['map']]}键" for p in e["metadata"])
        detail = f"{columns}被拆成多层路径。即使首段键存在，值也是字符串，无法继续取字段。"
        detail += "先核对原查询范围和整行筛选。若可用 kubernetes_jq_query，按完整键名读取，并保留对象名。"
        if e["kind"] == "metadata_path":
            return step + "。" + detail
        return _describe({k: v for k, v in e.items() if k != "metadata"}, arrivals, source) + detail
    if "selector" in e:
        field = '"null"' if e["selector"] == "literal_null" else "metadata.name"
        note = f"field_selector 单独写了 {field}，缺少比较运算符。请核对字段和值，保留其他筛选。"
        if e["kind"] == "invalid_field_selector":
            return step + "。" + note
        step += "。" + note + "另查表格列"
    if e["kind"] == "invalid_column_path":
        reasons = {
            "wrapped_path": "把字段路径放进了数组下标",
            "quoted_key": "把双引号包住的键名当成了下标",
        }
        problems = "，".join(f"第 {p['column']} 列{reasons[p['reason']]}" for p in e["problems"])
        detail = f"{step}。{problems}。kubectl 的列解析器（k8s.io/kubectl v0.36.1）无法解析。"
        if any(p["reason"] == "quoted_key" for p in e["problems"]):
            return detail + (
                "若需带点或斜杠的标签键，Holmes 27c623e 建议用 kubernetes_jq_query。"
                "先核对原查询范围和整行筛选。"
            )
        return detail + "核对路径写法，保留所需列。"
    if e["kind"] == "literal_log_time":
        fields = " 和 ".join(e["fields"])
        note = f'{step}。{fields} 写成字符串 "null"，工具无法把它解析成时间。'
        if e["prior"]:
            note += (
                f"{_calls(e['prior'])} 在第 {e['prior_visible_from']} 轮已返回同一字段的时间解析错误提示。"
            )
        if e["fields"] == ["end_time"]:
            return note + "先确认结束时刻。仅在确实要查到当前时刻时才考虑 JSON 空值。"
        if e["fields"] == ["start_time"]:
            return note + "核对开始时刻或回看秒数，保留结束时间。"
        return note + "核对起止时间，不能自行取消两个边界。"
    if e["kind"] == "invalid_arguments":
        spot = f"参数第 {e['line']} 行第 {e['column']} 列无法按 JSON 解析。"
        if "field" in e:
            why = "缺少双引号" if e["problem"] == "unquoted" else "缺少值"
            spot += f"请核对 {e['field']} 是否{why}。"
        return f"{step}。{spot}"
    why, advice = decision_drift.REASONS[e["kind"]]
    if e["kind"] == "scope_conflict" and source is not None:
        return f"{step}。{why}" + _scope_evidence(e, source) + advice
    if e["prior"]:
        times = {arrivals.get(n) for n in e["prior"]}
        if len(times) == 1 and None not in times and (seen := times.pop()) <= e["turn"]:
            why += f"{_calls(e['prior'])} 的报错在第 {seen} 轮已可见。"
        else:
            why += "参见此前发出的 " + _calls(e["prior"]) + "。"
    if e["kind"] == "median_conflict":
        why += (
            f"{e['basis']} 共 {e['count']} 个数，排序后第 {e['rank']} 个为 {e['median_ms']} 毫秒，"
            f"报告写 {e['reported_ms']} 毫秒。"
        )
    return f"{step}。{why}{advice}"


def _observed(proof):
    logs = [page for page in proof["pages"] if "shown" in page]
    if logs:
        rows = []
        for page in logs:
            scope = "多容器合计" if page["multiple_containers"] else ""
            rows.append(f"#{page['issued']} {scope}显示 {page['shown']}/{page['available']} 行")
        return "补回了匹配的日志。" + "，".join(rows) + "。仅核实可见行。"
    fields = "补回了所查字段" if proof["state"] == "full" else "仅补回部分字段"
    if proof.get("fields") and proof.get("missing"):
        fields += f"。已见{_field_names(proof['fields'])}，此页仍未核实{_field_names(proof['missing'])}"
    aliases = [p["issued"] for p in proof["pages"] if p["ready_label"]]
    if aliases:
        fields += f"。{_calls(aliases)} 的 ready 别名不能证明端点已就绪"
    return fields + "。"


def _filter_note(check):
    n = check["issued"]
    total, hits = check["total"], check["matched"]
    intro = f"第 {check['visible_from']} 轮看到 #{n} 返回空页。"
    if check["multiple_containers"]:
        intro += "以下计数为多容器合计。"
    if not total:
        intro += "工具没有读到输入行。"
    elif not hits:
        intro += f"{total} 行中包含条件命中 0 行。对这批输入只撤掉排除条件仍然查空。"
    else:
        intro += f"{total} 行中命中 {hits} 行，全被排除。无法确认这些行是否在目标时段内。"
    if not check["first_query"]:
        return intro + "尚未见支持核对的同名 Pod 后查。"
    notes = [intro]
    for action in check["later"]:
        q = action["issued"]
        page = action.get("page")
        if q in check["first_query"] or q in check["first_rows"] or q in check["first_match"]:
            how = {"cleared": "取消了文本筛选", "impossible": "筛选仍互斥", "other": "另查同名 Pod"}[
                action["filters"]
            ]
            how += {"removed": "，取消了时间限制", "changed": "，更改了时间参数"}.get(action["window"], "")
            notes.append(f"第 {action['turn']} 轮 #{q} {how}。")
        if not page:
            continue
        if page["state"] == "empty" and q in check["first_query"]:
            notes.append(f"第 {page['visible_from']} 轮 #{q} 仍为空页。")
            if page["stage"] == "time":
                scope = "多容器合计，" if page["multiple_containers"] else ""
                notes.append(
                    f"{scope}通过文本条件的 {page['after_text']} 行都未通过时间筛选。请核对查询时段。"
                )
        if q in check["first_rows"] or q in check["first_match"]:
            scope = "多容器合计" if page["multiple_containers"] else ""
            notes.append(
                f"第 {page['visible_from']} 轮 #{q} {scope}显示 {page['shown']}/{page['available']} 行，"
                f"其中 {page['original_hits']} 行命中原包含词。"
            )
    if check["first_rows"]:
        shown = set(check["first_rows"] + check["first_match"])
        if any(r["window"] == "rolling" for r in check["later"] if r["issued"] in shown):
            notes.append("相对时窗可能移动。")
        notes.append("不能确认与原查询是同一批输入。")
    return "".join(notes)


def _address_note(check):
    if check["stage"] == "draft":
        text = (
            f"第 {check['turn']} 轮 #{check['issued']}。若查的是 discovery.k8s.io/v1 EndpointSlice，"
            "地址元素是字符串。取到地址后再读 .ip 会出错，应直接读取地址。"
        )
        if check["nested_ports"]:
            text += "还在端点内读了端口，请核对所属切片的端口。"
        return text
    text = f"第 {check['visible_from']} 轮看到 #{check['issued']}"
    if check["state"] == "exact":
        return text + f" 报错。第 {check['turn']} 轮发出的请求读取地址的 .ip，触发了字符串索引错误。"
    return text + " 的查询结果为空，不能确认是否执行到了地址取值。"


def _port_note(record):
    number = record["issued"]
    if record["stage"] == "draft":
        text = f"第 {record['turn']} 轮准备发出 #{number}，在单个端点内遍历端口。应从所属切片读端口。"
        if prior := record.get("prior"):
            if record["prior_state"] == "ambiguous":
                text += f"{_calls(prior)} 的空值报错位置未明，不能认定重犯。"
            else:
                text += f"{_calls(prior)} 已在同范围的这一取值处报错。"
        return text
    text = f"第 {record['visible_from']} 轮看到 #{number} 的报错。"
    if record["state"] == "located":
        return text + "在该工具的列表输入约定下，只有端点内的端口遍历能触发这条空值错误。"
    labels = {"addresses": "地址列表", "endpoints": "端点列表", "nested_ports": "端点内的端口列表"}
    choices = "、".join(labels[key] for key in record["possible_sources"])
    return text + f"{choices}均可能触发，无法确定具体位置。"


def _status_note(page):
    names = {
        "timestamp": "时间戳",
        "request_id": "请求编号",
        "duration": "耗时",
        "multiple": "时间戳、请求编号或耗时中的多项",
    }
    parts = "，".join(
        f"{page['fields'][key]} 行只在{name}里含有 500"
        for key, name in names.items()
        if key in page["fields"]
    )
    unseen = page["available"] - page["shown"]
    tail = f"另有 {unseen} 行未展示，内容未知。" if unseen else "仅说明这次展示的内容。"
    return (
        f"第 {page['visible_from']} 轮看到第 {page['turn']} 轮 #{page['issued']} 的回包。"
        f"若要查 HTTP 500，已显示的 {page['shown']} 行均未在状态字段命中。{parts}。"
        + tail
        + "请核对请求完成行的状态字段。"
    )


def _overview(result):
    """Summarize decisions once. Multiple argument checks may refer to one action."""
    n = result["summary"]
    latest = result.get("action_scope")
    columns = result.get("column_scope")
    times = result.get("time_scope")
    if latest:
        located = latest["runs"]
    elif columns:
        located = columns["with_issue_including_columns"]
    elif times:
        located = times["with_issue_including_time"]
    else:
        located = result["issues"]["with_issue"]
    if n["runs"] == 1:
        first = decision_drift.earliest(result["records"][0])
        if first:
            phrase = "待复核的判断" if any(e["kind"] == "scope_conflict" for e in first) else "问题动作"
            yield f"共 {n['turns']} 轮决策。最早在第 {first[0]['turn']} 轮发现 {len(first)} 个{phrase}。"
        else:
            text = f"共 {n['turns']} 轮决策。"
            for item in result["records"][0].get("address_checks", ()):
                if item.get("state") == "exact":
                    text += f"第 {item['visible_from']} 轮的回包证实第 {item['turn']} 轮取错了地址字段。"
                    break
            yield text
    else:
        intro = f"{n['runs']} 份记录，共 {n['turns']} 轮决策。{located} 份能定位到具体动作。"
        if latest:
            intro += f"{latest['actions']} 个待查动作分布在 {latest['turns']} 轮。"
        yield intro
    if split := result.get("finding_scope"):
        local, review = split["local"], split["review"]
        yield (
            f"{local['actions']} 个动作可直接核验，分布在 {local['turns']} 轮。"
            f"另有 {review['actions']} 处判断需要复核，暂不计为已证实的错误。"
        )
    if times:
        yield f"发现 {times['drafts']} 次日志时间格式问题，已看到 {times['matching_diagnostics']} 次匹配的错误提示。"
    if columns:
        yield (
            f"{columns['drafts']} 次表格请求共 {columns['columns']} 列无法解析。"
            f"已看到 {columns['matching_diagnostics']} 次匹配的报错。"
        )
    if n["runs"] > 1 and (address := result.get("address_scope")):
        text = f"单列 {address['drafts']} 次地址取值风险。"
        if address["exact"]:
            text += (
                f"{address['exact']} 次由对应回包确认，其中 {address['overlap']} 次也在可直接核验的动作中。"
            )
        if address["untested_address"]:
            text += f"{address['untested_address']} 次查询结果为空。"
        if address["additional_runs"]:
            text += f"与草稿中可直接核实的动作相比，回包额外覆盖 {address['additional_runs']} 份调查。"
        yield text
    metadata = result.get("metadata_scope")
    if metadata:
        yield (
            f"{metadata['drafts']} 次表格查询按多层路径读取字符串，涉及 {metadata['annotations']} 个注解列、"
            f"{metadata['labels']} 个标签列。即使没有报错，也无法按该路径读到完整键的值。"
        )
    if latest and latest["selector_drafts"]:
        yield (
            f"{latest['selector_drafts']} 次字段选择器缺少运算符，"
            f"已看到 {latest['matching_diagnostics']} 次匹配的报错。"
        )
    if n["runs"] > 1:
        for name, summary in (
            ("日志时间", times),
            ("表格列", columns),
            ("字段选择器", latest),
            ("元数据路径", metadata),
        ):
            if summary and (summary["additional_runs"] or summary["earlier_runs"]):
                added, earlier = summary["additional_runs"], summary["earlier_runs"]
                parts = []
                if added:
                    parts.append(f"新增 {added} 份")
                if earlier:
                    parts.append(f"{earlier} 份能提前定位")
                yield f"加入{name}检查后，" + "，".join(parts) + "。"


def render(result):
    lines = ["# 哪一步值得复查？", "", *_overview(result)]
    lines.append("编号按发出顺序。只核对局部动作，不判断最终误诊原因。")
    if "through_turn" in result:
        lines.append(
            f"截至第 {result['through_turn']} 轮助手决策。包括本轮草稿，不含本轮发出请求的回包及后续记录。"
        )
    if "window_comparison" in result:
        count = result["window_comparison"]
        text = "另查工具时间范围。按 Holmes 27c623e 整秒版推演，"
        if tail := count.get("tail"):
            text += f"{count['calls']} 次完全错开，{tail['calls']} 次只覆盖部分时段。"
            if tail["unverified"] == tail["calls"]:
                text += "部分覆盖的请求暂无可核实回包。"
            else:
                text += f"部分覆盖中，{tail['nonempty']} 次有返回行，{tail['empty']} 次为空页。"
                if tail["unverified"]:
                    text += f"还有 {tail['unverified']} 次暂无可核实回包。"
                if tail["nonempty"]:
                    text += "有返回行也无法确认查到了末尾。"
        elif count["calls"]:
            text += f"{count['runs']} 份调查的 {count['turns']} 轮中有 {count['calls']} 次与请求完全错开。"
        else:
            text += "未见与请求完全错开的范围。"
        lines.append(
            text + "毫秒修正版能保留请求范围。只比较参与时间过滤的容器时刻，缺时刻的行可能绕过筛选。"
            "先核实实际版本，不能据此认定漏行或把它计为 Agent 错误。"
        )
    if any("evidence_history" in r for r in result["records"]):
        lines.append(
            "仅在交卷后，用同一份终稿逐轮复核。下方比较提示是否出现及引用哪些页，不能推断作者何时形成判断。"
        )
    if any("evidence_trace" in r for r in result["records"]):
        lines.append(
            "证据复核固定提交内容，只遮挡工具回包正文。结果只解释检查器的提示，无法推断原作者会如何改答。"
        )
    if "archive_comparison" in result:
        lines.append("括号中标出不同的归档编号。未标注的调用两边同号。")
    for row in result["records"]:
        label = row["run"] or "当前调查"
        lines += ["", f"## {label}", ""]
        start = len(lines)
        arrivals = {error["issued"]: error["visible_from"] for error in row["errors"]}
        port_replies = {p["issued"] for p in row.get("port_checks", ()) if p["stage"] == "reply"}
        earliest = decision_drift.earliest(row)
        address_replies = {p["issued"] for p in row.get("address_checks", ()) if p.get("state") == "exact"}
        container_replies = {p["issued"] for p in row.get("container_checks", ())}
        if not earliest and not address_replies and not container_replies:
            lines.append("未定位到能证实的参数解析问题或决策矛盾。")
        times = row.get("time_checks", ())
        for event in decision_drift.actions(row):
            when = "首次" if event in earliest else "后续"
            lines.append(f"- **{when}**　" + _describe(event, arrivals, row.get("answer_evidence")))
        for check in row.get("selector_checks", ()):
            if check["stage"] == "reply":
                lines.append(
                    f"- 第 {check['visible_from']} 轮看到 #{check['issued']} 返回的报错指向 field_selector。"
                )
        for check in row.get("column_checks", ()):
            if check["stage"] == "reply":
                lines.append(
                    f"- 第 {check['visible_from']} 轮看到 #{check['issued']} 返回的报错指向第 {check['column']} 列。"
                )
        for check in row.get("container_checks", ()):
            lines.append(
                f"- 第 {check['turn']} 轮发出 #{check['issued']}，第 {check['visible_from']} 轮看到回包。"
                + decision_columns.describe_container(check["column"], check.get("field", "image"))
            )
        for check in times:
            if check["stage"] == "reply":
                tail = "两个字段均有问题，单凭回包无法区分报错位置。" if len(check["fields"]) > 1 else ""
                lines.append(
                    f"- 第 {check['visible_from']} 轮看到 #{check['issued']} 返回时间解析错误提示。" + tail
                )
        window_checks = [*row.get("window_checks", ()), *row.get("window_tail_checks", ())]
        for check in sorted(window_checks, key=lambda w: w["issued"]):
            lines.append("- **工具时间范围**　" + decision_windows.describe(check))
        for check in row.get("filter_checks", ()):
            lines.append("- **后查**　" + _filter_note(check))
        for check in row.get("address_checks", ()):
            lines.append("- **地址核查**　" + _address_note(check))
        for record in row.get("port_checks", ()):
            lines.append("- **端口核查**　" + _port_note(record))
        for page in row.get("status_pages", ()):
            lines.append("- **日志命中**　" + _status_note(page))
        losses = {
            item["issued"]: item for key in ("column_losses", "endpoint_changes") for item in row.get(key, ())
        }
        for gap in row["gaps"]:
            lines.append(_gap_note(gap, losses))
        linked_table = {
            c["issued"]
            for key in ("selector_checks", "column_checks")
            for c in row.get(key, ())
            if c["stage"] == "reply"
        }
        for error in row["errors"]:
            if proof := error.get("followup"):
                lines.append(
                    f"- #{error['issued']} 的错误在第 {error['visible_from']} 轮可见。"
                    f"第 {proof['visible_from']} 轮从 {_calls(proof['issued'])} {_observed(proof)}"
                )
            elif error["issued"] not in port_replies | address_replies | linked_table | container_replies:
                lines.append(
                    f"- 第 {error['visible_from']} 轮看到 #{error['issued']} 报错"
                    f"（第 {error['turn']} 轮发出，{_ERROR_NAMES[error['kind']]}），补证状态未知。"
                )
        if "terminal" in row:
            lines.append("- **提交时另查**　" + decision_terminal.describe(row["terminal"]))
        for check in row.get("exclusion_log_checks", ()):
            lines.append("- **排除理由复核**　" + decision_log_scope.describe(check))
        if row.get("evidence_history"):
            from scripts import drift_evidence_history

            for item in row["evidence_history"]:
                lines.append("- **终稿回看**　" + drift_evidence_history.describe(item))
        if row.get("evidence_trace"):
            from scripts import drift_evidence_trace

            for item in row["evidence_trace"]:
                lines.append("- **证据复核**　" + drift_evidence_trace.describe(item))
        if "archive_by_issued" in row:
            lines[start:] = [drift_positions.label(line, row["archive_by_issued"]) for line in lines[start:]]
    return "\n".join(lines)


def _population(batches):
    """Count investigations and actions separately. One draft suffices for a mixed tie."""
    actions = [a for batch in batches for a in batch]
    return {
        "runs_with_draft": sum(any(a["verified_by"] == "draft" for a in batch) for batch in batches),
        "runs_reply_only": sum(
            bool(batch) and all(a["verified_by"] == "reply" for a in batch) for batch in batches
        ),
        "actions": len(actions),
        "tool_draft": sum(a["issued"] is not None and a["verified_by"] == "draft" for a in actions),
        "tool_reply": sum(a["issued"] is not None and a["verified_by"] == "reply" for a in actions),
        "answer": sum(a["issued"] is None for a in actions),
    }


def _verified_counts(report):
    batches = [decision_drift.verified_actions(row) for row in report["records"]]
    first = [decision_drift.first_verified(row) for row in report["records"]]
    return {
        "version": 1,
        "checked_prefixes": report["checked_prefixes"],
        **({"through_turn": report["through_turn"]} if "through_turn" in report else {}),
        "runs": len(batches),
        "located": sum(bool(b) for b in first),
        "tied_first_runs": sum(len(b) > 1 for b in first),
        "first": _population(first),
        "all": _population(batches),
    }


def _render_counts(summary):
    n = summary["runs"]
    located = summary["located"]
    lines = []
    if "through_turn" in summary:
        lines.append(f"只看到第 {summary['through_turn']} 轮草稿，未使用本轮回包。")
    lines.append(
        f"{n} 份调查中有 {located} 份能定位，{n - located} 份证据不足。最早出问题的轮次有并列动作的共 {summary['tied_first_runs']} 份。"
    )
    for key, name in (("first", "每份最早的问题轮"), ("all", "全部可见轮次")):
        row = summary[key]
        lines.append(
            f"{name}，{row['runs_with_draft']} 份能在草稿中核实至少一项，{row['runs_reply_only']} 份仅凭回包核实。"
            f"共 {row['actions']} 个动作，含 {row['tool_draft']} 个可从草稿核实的工具动作、"
            f"{row['tool_reply']} 个需回包核实的工具动作和 {row['answer']} 个终稿判断。"
        )
    lines.append("最早按动作发生轮确定。同轮并列按调查只计一次，按动作分别计数。")
    return "\n".join(lines)


def _compact_verified(report, *, followup=False):
    """Separate opt-in view. Keep the old diagnostic series and its first action untouched."""
    rows = []
    count = 0
    for record in report["records"]:
        verified = decision_drift.verified_actions(record)
        count += len(verified)
        first = decision_drift.first_verified(record)
        if "archive_by_issued" in record:
            slots = record["archive_by_issued"]
            for item in first:
                if item["issued"] is not None:
                    item["archive"] = slots[item["issued"] - 1]
        row = {"run": record["run"], "turns": record["turns"], "first_verified": first}
        if followup:
            from scripts import drift_first_followup

            row["followups"] = drift_first_followup.project(record, first)
        rows.append(row)
    return {
        "version": 1,
        "checked_prefixes": report["checked_prefixes"],
        "runs": len(rows),
        "located": sum(bool(row["first_verified"]) for row in rows),
        "verified_actions": count,
        "records": rows,
    }


def _followup_notes(row):
    from scripts import drift_first_followup

    for change in row.get("changes", ()):
        if change["kind"] == "selector_to_service_label":
            from scripts import drift_table_sources

            yield drift_table_sources.describe(change)
            continue
        loss = {change["issued"]: change["loss"]} if "loss" in change else {}
        yield _gap_note(change, loss).removeprefix("- ")
    if queries := row.get("metadata_queries"):
        from scripts import drift_metadata_first

        confirmed = {p["issued"] for p in row.get("metadata_pages", ())}
        for query in queries:
            if query["issued"] in confirmed:
                yield f"第 {query['turn']} 轮首次再查同类资源，见 #{query['issued']}。"
            else:
                yield drift_metadata_first.describe(query)
    notes = list(drift_first_followup.page_notes(row))
    yield from notes
    if check := row.get("filter_check"):
        yield _filter_note(check)
    if proof := row.get("single_page"):
        fields = ""
        if proof["state"] == "full" and proof["fields"] != ["logs"]:
            fields = f"已见{_field_names(proof['fields'])}。"
        yield f"第 {proof['visible_from']} 轮从 {_calls(proof['issued'])} {_observed(proof)}{fields}"
    elif not notes and not check:
        yield "截至当前，尚未核实后查补到了哪些目标字段。"


def _render_verified(compact, report):
    lines = [
        "# 最早能核实的问题动作",
        "",
        (
            f"{compact['runs']} 份调查中有 {compact['located']} 份能定位，共核实 {compact['verified_actions']} 个动作。"
            "下方仅列每份最早一轮的已核实动作。"
        ),
        "按发出顺序编号，保留同轮并列。局部错误不能直接解释最终误诊。",
    ]
    if "through_turn" in report:
        lines.append(f"只看至第 {report['through_turn']} 轮的草稿，不含这次请求的回包。")
    records = compact["records"]
    shared = [{} for _ in records]
    if sources := [item for row in records for item in row.get("followups", ())]:
        from scripts import drift_first_followup

        covered = sum(map(drift_first_followup.has_followup, sources))
        usage = [drift_first_followup.followup_usage(row.get("followups", ())) for row in records]
        requests = sum(item[0] for item in usage)
        replies = sum(item[1] for item in usage)
        shared = [item[2] for item in usage]
        lines.append(
            f"各调查最早出问题的 {len(sources)} 次工具调用中，{covered} 次能核对后续请求变化或回包。"
            f"去重后，关联的后续请求共 {requests} 次，其中 {replies} 次有可核对的回包证据。"
            "不能据此推断作者已主动纠正。"
        )
    for brief, record, common in zip(records, report["records"], shared, strict=True):
        lines.extend(["", "## " + (brief["run"] or "当前调查"), ""])
        if not brief["first_verified"]:
            lines.append("截至当前，没有足够证据定位。")
            continue
        arrivals = {e["issued"]: e["visible_from"] for e in record["errors"]}
        for number, origins in common.items():
            text = f"后续 #{number} 同时关联 {_calls(origins)}，只计一次。"
            if "archive_by_issued" in record:
                text = drift_positions.label(text, record["archive_by_issued"])
            lines.append(text)
        later = {r["issued"]: r for r in brief.get("followups", ())}
        for item in brief["first_verified"]:
            if item["verified_by"] == "draft":
                text = _describe(item, arrivals) + "本轮草稿即可核实。"
            else:
                where = (
                    f"第 {item['turn']} 轮发出 #{item['issued']}，"
                    f"第 {item['verified_from']} 轮选择前已能从回包核实。"
                )
                if item["kind"] == "container_index":
                    issue = decision_columns.describe_container(item["column"], item.get("field", "image"))
                else:
                    issue = {
                        "address_index": "对地址字符串读取了 .ip，应直接取地址。",
                        "nested_port_iteration": "在端点内遍历了空的端口字段，应检查所属切片的端口。",
                    }[item["kind"]]
                text = where + issue
            if "archive_by_issued" in record:
                text = drift_positions.label(text, record["archive_by_issued"])
            lines.append("- " + text)
            if linked := later.get(item["issued"]):
                for note in _followup_notes(linked):
                    if "archive_by_issued" in record:
                        note = drift_positions.label(note, record["archive_by_issued"])
                    lines.append("  - " + note)
    return "\n".join(lines)


def _after_replies(messages, number=None, *, verify=False):
    """Use a complete batch without requiring a model response after the replies."""
    from triage import drift_prompt

    _require(type(messages) is list)
    if number is not None:
        _require(type(number) is int and number > 0)
        end = len(_through(messages, number))
        while end < len(messages) and messages[end].get("role") == "tool":
            end += 1
        messages = messages[:end]
    result = drift_prompt.verified_batch(messages, compacted=False)
    _require(number is None or result["turn"] == number)
    if verify:
        draft = messages[: -result["replies"]]
        report = decision_drift.locate(draft, compacted=False)
        _require(report and report["turns"] == result["turn"] and report["last"] == "tools")
        _check_steps(draft, report)
        direct = [v for v in decision_drift.verified_actions(report) if v["turn"] == result["turn"]]
        confirmed = [v for v in result["actions"] if v["verified_by"] == "draft"]
        _require([(v["issued"], v["kind"]) for v in direct] == [(v["issued"], v["kind"]) for v in confirmed])
    return result


def _batch_output(args):
    number = args.after_replies
    if number == "last":
        _require(args.stdin)
        number = None
    else:
        _require(number.isascii() and number.isdecimal())
        number = int(number)
    ((_, data),) = dispatch_review._inputs(args)
    if args.stdin:
        _require(type(data) is dict and data.keys() == {"messages", "compacted"})
        _require(data["compacted"] is False)
        data = data["messages"]
    row = _after_replies(data, number, verify=args.verify)
    if args.json:
        return json.dumps({"version": 1, **row}, allow_nan=False)
    lines = [f"第 {row['turn']} 轮的 {row['replies']} 个回包已收齐。只核对本批请求。"]
    lines.extend("- " + item["note"] for item in row["actions"])
    if not row["actions"]:
        lines.append("本批没有足够证据定位问题。")
    return "\n".join(lines)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    choice = cli.add_mutually_exclusive_group(required=True)
    choice.add_argument("--run", metavar="FL07-r2")
    choice.add_argument("--learn", action="store_true", help="Only the pinned FL learning cohort")
    choice.add_argument("--stdin", action="store_true", help="UTF-8 object with messages and compacted=false")
    cli.add_argument("--json", action="store_true")
    cli.add_argument(
        "--after-replies",
        nargs="?",
        const="last",
        metavar="N",
        help="Only the complete tool batch from turn N. Omit N for stdin ending with all tool replies.",
    )
    cli.add_argument(
        "--first-verified",
        action="store_true",
        help="Only the earliest tied verified actions. Exclude review-only and hypothetical findings.",
    )
    cli.add_argument(
        "--counts-only",
        action="store_true",
        help="With --first-verified, separate earliest and all verified actions without emitting records",
    )
    cli.add_argument(
        "--followup",
        action="store_true",
        help="With --first-verified, include subsequent changes and evidence visible in this prefix.",
    )
    cli.add_argument(
        "--trace-evidence",
        action="store_true",
        help="At submission only, withhold cited tool bodies and recheck the same terminal fields",
    )
    cli.add_argument(
        "--evidence-history",
        action="store_true",
        help="After submission, track changes in checks of this same answer across all earlier reply batches",
    )
    cli.add_argument(
        "--compare-windows",
        action="store_true",
        help="Separately model disjoint or shortened container time ranges on the pinned upstream vs fixed-ms-v1",
    )
    cli.add_argument(
        "--through-turn",
        type=int,
        metavar="N",
        help="Analyze only through assistant draft N, before its replies. For --run or --stdin.",
    )
    cli.add_argument(
        "--archive-map",
        action="store_true",
        help="Add archive positions after verifying the pinned FL cohort. Unavailable on stdin.",
    )
    cli.add_argument("--verify", action="store_true", help="Recheck each decision from a truncated prefix")
    args = cli.parse_args(argv)
    if args.evidence_history and (args.first_verified or args.after_replies is not None):
        cli.error("--evidence-history requires the full decision view")
    if args.counts_only and (
        not args.first_verified
        or args.followup
        or args.archive_map
        or args.compare_windows
        or args.trace_evidence
    ):
        cli.error("--counts-only requires --first-verified without additional evidence views")
    if args.followup and not args.first_verified:
        cli.error("--followup requires --first-verified")
    if args.through_turn is not None and (args.learn or args.archive_map or args.through_turn < 1):
        cli.error(
            "--through-turn requires a positive decision number and --run or --stdin without --archive-map"
        )
    if args.stdin and args.archive_map:
        cli.error("--archive-map needs a pinned investigation via --run or --learn")
    if args.after_replies is not None and (
        args.learn
        or args.first_verified
        or args.archive_map
        or args.compare_windows
        or args.trace_evidence
        or args.through_turn is not None
    ):
        cli.error("--after-replies is a separate view for --stdin or --run")
    try:
        if args.after_replies is not None:
            result = _batch_output(args)
        elif args.counts_only:
            counts = _verified_counts(collect(args))
            result = json.dumps(counts, allow_nan=False) if args.json else _render_counts(counts)
        elif args.first_verified:
            report = collect(args)
            compact = _compact_verified(report, followup=args.followup)
            result = json.dumps(compact, allow_nan=False) if args.json else _render_verified(compact, report)
        else:
            report = collect(args)
            result = json.dumps(report, allow_nan=False) if args.json else render(report)
        sys.stdout.buffer.write((result + "\n").encode("utf-8"))
    except Exception:  # noqa: BLE001 - never print partially processed histories or exception details
        cli.exit(2, "Could not verify the complete uncompressed history.\n")


if __name__ == "__main__":
    main()
