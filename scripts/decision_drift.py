"""Locate first supported decision contradictions in local, uncompressed Holmes prefixes."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from scripts import dispatch_review, drift_receipts
from triage import decision_drift, decision_terminal

_require = dispatch_review._require


def _check_steps(messages, report):
    """Independently truncate the timeline and retain ties including source coordinates."""
    seen, gaps, syntax = [], [], []
    for i, msg in enumerate(messages):
        if msg["role"] == "assistant":
            step = decision_drift.pending(messages[: i + 1], compacted=False)
            _require(step is not None)
            expected = report.get("terminal") if i == len(messages) - 1 else None
            _require(step.get("terminal") == expected)
            seen.extend(step["events"])
            gaps.extend(step["gaps"])
            syntax.extend(step["syntax"])
    _require(seen == report["events"] and gaps == report["gaps"] and syntax == report["syntax"])
    combined = sorted([*syntax, *seen], key=lambda x: (x["turn"], x["issued"] or 0))
    _require([e for e in combined if e["turn"] == combined[0]["turn"]] == report["first_issue"])
    _require([e for e in seen if e["turn"] == seen[0]["turn"]] == report["first"])
    drift_receipts.check(messages, report)


def collect(args):
    runs = []
    for label, data in dispatch_review._inputs(args):
        if args.stdin:
            _require(type(data) is dict and data.keys() == {"messages", "compacted"})
            _require(data["compacted"] is False)
            data = data["messages"]
        report = decision_drift.locate(data, compacted=False)
        _require(report is not None)
        if args.verify:
            _check_steps(data, report)
        runs.append({"run": label, **report})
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
        "summary": summary,
        "issues": issues,
        "records": runs,
    }


def _calls(numbers):
    return "、".join(f"#{n}" for n in numbers)


def _describe(e):
    step = f"第 {e['turn']} 轮"
    if e["issued"] is None:
        step += f"提交 {e['field']}"
    else:
        step += f" 发出 #{e['issued']}"
    if e["kind"] == "invalid_arguments":
        spot = f"参数第 {e['line']} 行第 {e['column']} 列无法按 JSON 解析。"
        if "field" in e:
            why = "缺少双引号" if e["problem"] == "unquoted" else "缺少值"
            spot += f"请核对 {e['field']} 是否{why}。"
        return f"{step}。{spot}"
    why, advice = decision_drift.REASONS[e["kind"]]
    if e["prior"]:
        why += "参见此前发出的 " + _calls(e["prior"]) + "。"
    if e["kind"] == "median_conflict":
        why += (
            f"共 {e['count']} 个数，排序后第 {e['rank']} 个为 {e['median_ms']} 毫秒，"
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
    aliases = [p["issued"] for p in proof["pages"] if p["ready_label"]]
    if aliases:
        fields += f"。{_calls(aliases)} 的 ready 别名不能证明端点已就绪"
    return fields + "。"


def render(result):
    n = result["summary"]
    lines = [
        "# 哪一步值得复查？",
        "",
        (
            f"{n['runs']} 份记录，{n['turns']} 轮决策。"
            f"{n['with_tool_error']} 份有已识别的工具报错，{n['with_conflict']} 份能指出具体矛盾。"
        ),
        f"把参数解析问题一并计入，{result['issues']['with_issue']} 份能定位到具体动作。",
        "编号按发出顺序。只核对局部动作，不判断最终误诊原因。",
    ]
    for row in result["records"]:
        label = row["run"] or "当前调查"
        lines += ["", f"## {label}", ""]
        if not row["first_issue"]:
            lines.append("未定位到能证实的参数解析问题或决策矛盾。")
        for event in sorted([*row["syntax"], *row["events"]], key=lambda x: (x["turn"], x["issued"] or 0)):
            when = "首次" if event in row["first_issue"] else "后续"
            lines.append(f"- **{when}**　" + _describe(event))
        for gap in row["gaps"]:
            lines.append(
                f"- 第 {gap['turn']} 轮 #{gap['issued']} 相比 {_calls(gap['prior'])} 少查了字段。"
                "可能在分步核查，仅提示检查是否补齐。"
            )
        if "terminal" in row:
            lines.append("- **提交时另查**　" + decision_terminal.describe(row["terminal"]))
        for error in row["errors"]:
            if proof := error.get("followup"):
                lines.append(
                    f"- #{error['issued']} 的错误在第 {error['visible_from']} 轮可见。"
                    f"第 {proof['visible_from']} 轮从 {_calls(proof['issued'])} {_observed(proof)}"
                )
            elif error in row["first_error"]:
                lines.append(f"- 第 {error['visible_from']} 轮看到 #{error['issued']} 报错，补证状态未知。")
    return "\n".join(lines)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    choice = cli.add_mutually_exclusive_group(required=True)
    choice.add_argument("--run", metavar="FL07-r2")
    choice.add_argument("--learn", action="store_true", help="Only the pinned FL learning cohort")
    choice.add_argument("--stdin", action="store_true", help="UTF-8 object with messages and compacted=false")
    cli.add_argument("--json", action="store_true")
    cli.add_argument("--verify", action="store_true", help="Recheck each decision from a truncated prefix")
    args = cli.parse_args(argv)
    try:
        report = collect(args)
        result = json.dumps(report, allow_nan=False) if args.json else render(report)
        sys.stdout.buffer.write((result + "\n").encode("utf-8"))
    except Exception:  # noqa: BLE001 - never print partially processed histories or exception details
        cli.exit(2, "Could not verify the complete uncompressed history.\n")


if __name__ == "__main__":
    main()
