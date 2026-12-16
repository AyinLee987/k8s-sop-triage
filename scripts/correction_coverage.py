"""Rebuild local correction opportunities, then join old labels. Never assign new grades."""

from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    currency_draft,
    dispatch_comparison,
    review_queue_audit,
    trajectory_cost,
)
from triage import (
    diagnosis_draft,
    dispatch_draft,
    holmes_io,
    log_coverage,
    reported_series,
    trajectory,
    wording,
)


def _require(ok):
    if not ok:
        raise ValueError("inconsistent correction evidence")


def _drafts(messages, rows):
    """Map successful private previews back to issue numbers, using prefixes only."""
    wanted = {(r["turn"], r["position"]): r["issued"] for r in rows if r["preview"]}
    _require(len(wanted) == sum(r["preview"] for r in rows))
    turns = {turn for turn, _ in wanted}
    turn = 0
    ready = set()
    checked = set()
    for i, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        turn += 1
        if turn not in turns:
            continue
        draft = dispatch_draft.prepare(messages[: i + 1], static_checks=True)
        checked.add(turn)
        if draft.state == "held":
            continue
        _require(draft.state == "ready")
        positions = {pos for t, pos in wanted if t == turn}
        _require(len(draft.positions) == len(positions) and set(draft.positions) == positions)
        ready.update(wanted[turn, pos] for pos in positions)
    _require(checked == turns)
    return ready


def freeze(raw):
    baseline = dispatch_comparison.audit(raw, static_checks=True)
    rows = baseline["rows"]
    ready = _drafts(holmes_io.history(raw), rows)
    trace = trajectory.review(raw)
    syntax = diagnosis_draft.diagnostic(raw, trace)
    plan = wording.plan(raw, trace, reported_series.inspect(raw, trace), log_coverage.inspect(raw, trace), None)
    preview = wording.preview(raw, plan)
    fields = []
    if preview:
        for edit, change in zip(plan["edits"], preview["fields"], strict=True):
            _require(edit["field"] == change["field"] and change["before"] != change["after"])
            fields.append({"field": edit["field"], "code": edit["code"]})
    currency = currency_draft.audit(raw)
    for change in currency.get("changes", []):
        fields.append({"field": change["field"], "code": "currency_timing"})
    _require(len(fields) == len({row["field"] for row in fields}))
    _require(not fields or trace["state"] in ("review", "no_flags"))
    return {
        "total_tokens": baseline["total_tokens"],
        "requests": baseline["requests"],
        "state": trace["state"],
        "report_turn": trace["turns"],
        "syntax": None
        if not syntax
        else {
            "ambiguous": bool(syntax["alternative_splits"]),
            "trailing_markers": bool(syntax["trailing_markers"]),
        },
        "fields": fields,
        "calls": [
            {
                **{k: r[k] for k in ("issued", "turn", "call", "position", "before", "after", "visible_from")},
                "draft": r["issued"] in ready,
            }
            for r in rows
        ],
    }


def _groups(run):
    calls = run["calls"]
    drafts = any(c["draft"] for c in calls)
    edits = bool(run["fields"])
    syntax = run["syntax"] is not None
    return {
        "before": any(c["before"] for c in calls),
        "after": any(c["after"] for c in calls),
        "either": bool(calls),
        "tool_draft": drafts,
        "report_draft": edits,
        "both_drafts": drafts and edits,
        "either_draft": drafts or edits,
        "syntax": syntax,
        "with_syntax": drafts or edits or syntax,
        "warnings_only": not (drafts or edits or syntax) and bool(calls),
        "no_signal": not (drafts or edits or syntax or calls),
    }


def summarize(runs, labels):
    _require(runs and runs.keys() == labels.keys())
    counts = {}
    for name, run in runs.items():
        passed = labels[name]["passed"]
        _require(type(passed) is bool)
        for key, hit in {"all": True, **_groups(run)}.items():
            bucket = counts.setdefault(key, {"runs": 0, "passed": 0, "failed": 0})
            if hit:
                bucket["runs"] += 1
                bucket["passed" if passed else "failed"] += 1
    calls = [r for run in runs.values() for r in run["calls"]]
    return {
        "coverage": counts,
        "requests": sum(run["requests"] for run in runs.values()),
        "calls": {
            "before": sum(bool(r["before"]) for r in calls),
            "after": sum(bool(r["after"]) for r in calls),
            "both": sum(bool(r["before"] and r["after"]) for r in calls),
            "either": len(calls),
            "drafts": sum(r["draft"] for r in calls),
        },
        "fields": sum(len(run["fields"]) for run in runs.values()),
    }


def collect():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in files) == trajectory_cost.FILES)
    runs, digests = {}, {}
    for path in files:
        data = holmes_io.read_payload(path)
        runs[path.name] = freeze(holmes_io.parse_object(data))
        digests[path.name] = sha256(data).hexdigest()
    labels, checks = review_queue_audit.checked_grades(runs, digests, verify_snapshot=True)
    return {
        "version": 1,
        **checks,
        **summarize(runs, labels),
        "runs": {name: {**run, "passed": labels[name]["passed"]} for name, run in runs.items()},
    }


def render(report):
    c = report["calls"]
    titles = {
        "all": "全部调查",
        "before": "派发前提醒",
        "after": "回包后提醒",
        "either": "任一工具提醒",
        "tool_draft": "已生成工具参数副本",
        "report_draft": "有报告文字修订",
        "both_drafts": "两类草稿都有",
        "either_draft": "任一种草稿",
        "syntax": "有格式建议",
        "with_syntax": "有草稿或格式建议",
        "warnings_only": "只有工具提醒",
        "no_signal": "以上均未触发",
    }
    lines = [
        "# 哪些排障轨迹有具体改法",
        "",
        (
            f"共 {report['requests']} 次工具调用。发出前有 {c['before']} 次提醒，回包后有 {c['after']} 次，"
            f"其中 {c['both']} 次针对同一调用，去重后 {c['either']} 次。"
            f"实际生成 {c['drafts']} 份单次调用的参数副本，另有 {report['fields']} 处报告文字修订。"
        ),
        "",
        "按调查统计。同一调查可能命中多行。最后三行互斥，合计为全部调查。",
        "",
        "| 检查 | 调查数 | 原判通过 | 原判未通过 |",
        "|---|---:|---:|---:|",
    ]
    for key, title in titles.items():
        b = report["coverage"][key]
        lines.append(f"| {title} | {b['runs']} | {b['passed']} | {b['failed']} |")
    lines.extend(
        [
            "",
            "## 逐份核对",
            "",
            "工具编号按发出顺序，JSON 同时保留归档调用号、轮次及同批位置。格式建议可能有歧义或残留协议标记。",
            "",
            "| 调查 | 原判 | 工具提醒编号 | 参数副本编号 | 报告修订字段 | 格式建议 |",
            "|---|---|---|---|---|---|",
        ]
    )
    for name, r in report["runs"].items():
        calls = "、".join(str(c["issued"]) for c in r["calls"]) or "—"
        drafts = "、".join(str(c["issued"]) for c in r["calls"] if c["draft"]) or "—"
        fields = "、".join(f"`{e['field']}`" for e in r["fields"]) or "—"
        state = "通过" if r["passed"] else "未通过"
        notes = []
        if r["syntax"]:
            if r["syntax"]["ambiguous"]:
                notes.append("分项有歧义")
            if r["syntax"]["trailing_markers"]:
                notes.append("末尾有标记")
            if not notes:
                notes.append("标点")
        lines.append(f"| {name[:-5]} | {state} | {calls} | {drafts} | {fields} | {'、'.join(notes) or '—'} |")
    lines.extend(
        [
            "",
            (
                "先从原始学习轨迹独立生成各项建议，再核对原始判分、盲评键和批次。"
                "各份副本独立于原回答和彼此，未串联运行。未调用模型、派发工具、改写原报告或重判。"
                "这些数字描述建议覆盖面，不能用于估算净增通过数。"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = collect()
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
        OSError,
    ):
        parser.error("cannot verify frozen correction evidence or grading inputs")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    else:
        print(render(report), end="")


if __name__ == "__main__":
    main()
