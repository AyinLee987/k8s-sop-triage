"""Audit actual later reads separately from the old, fixed-row log comparisons."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_retry_review, review_queue_audit, trajectory_cost
from triage import (
    holmes_io,
    log_claim_evidence,
    log_funnel,
    log_relaxation,
    log_retry,
    log_stages,
    query_review,
    tool_followup,
)


def _require(ok):
    if not ok:
        raise ValueError("inconsistent text-filter follow-up")


def _classify(old, new):
    """Empty and absent text have the same filtering effect but can change request identity."""
    changes = []
    aliases = []
    for key in ("filter", "exclude_filter"):
        if old[key] == new[key]:
            continue
        if new[key]:
            return None
        if old[key]:
            changes.append(key)
        else:
            aliases.append(key)
    return changes, aliases


def _outcome(raw, n, params, pages, requests, replies):
    if n in pages:
        row = pages[n]
        return {
            "state": "empty",
            "total": row["total"],
            "available": 0,
            "shown": 0,
            "multiple_containers": row["multiple_containers"],
            "stage": row["stage"],
        }
    call = raw["tool_calls"][n - 1]
    cid = call["tool_call_id"]
    result = call["result"]
    if (
        log_claim_evidence._consistent(call, requests[cid], replies[cid])
        and holmes_io._same_json(result.get("params"), params)
        and tool_followup._verified(raw, replies, n, params)
        and (counts := log_funnel.visible_totals(params, result["data"]))
    ):
        return {"state": "nonempty", **counts}
    return {"state": "unverified"}


def audit(raw):
    history = holmes_io.evidence_history(raw)
    requests, replies = holmes_io.completed_tools(history)
    calls = raw["tool_calls"]
    indices = {c["tool_call_id"]: i for i, c in enumerate(calls, 1)}
    _require(len(indices) == len(calls) and indices.keys() == requests.keys())
    decisions, _ = log_retry_review._freeze(history, indices)
    _require(decisions == log_retry.scan(history, indices)["decisions"])
    pages = {p["call"]: p for p in log_relaxation.inspect(raw)}
    args = {
        indices[cid]: query_review._object(req["function"]["arguments"])
        for cid, req in requests.items()
        if req["function"]["name"] == log_retry.TOOL
    }
    comparisons = 0
    aliases_only = []
    rows = []
    for d in decisions:
        if d["state"] != "compare":
            continue
        comparisons += 1
        (prior,) = d["prior"]
        n = d["call"]
        older, current = args[prior], args[n]
        page = pages[prior]
        _require(
            page["visible_from"] == d["visible_from"] <= d["turn"]
            and log_stages._scope(older)
            and log_stages._scope(current)
            and older["pod_name"] == current["pod_name"]
        )
        contrast = _classify(older, current)
        if contrast is None:
            continue
        clear, aliases = contrast
        if not clear:
            if aliases:
                aliases_only.append(n)
            continue
        (option,) = [o for o in page["options"] if o["clear"] == clear]
        outcome = _outcome(raw, n, current, pages, requests, replies)
        rows.append(
            {
                "prior": prior,
                "call": n,
                "turn": d["turn"],
                "prior_visible": page["visible_from"],
                "service": page["service"],
                "identical": page["identical"],
                "fields": clear,
                "inactive_changes": aliases,
                "other_changes": [k for k in d["changes"] if k not in clear],
                "clock": d["clock"],
                "old_total": page["total"],
                "old_multiple_containers": page["multiple_containers"],
                "fixed_window": option["eligible"],
                "minimal": clear in page["minimal"],
                "actual": outcome,
            }
        )
    return {"compared": comparisons, "aliases_only": aliases_only, "rows": rows}


def summarize(runs):
    pairs = [(name, row) for name, r in runs.items() for row in r["rows"]]
    outcomes = Counter(r["actual"]["state"] for _, r in pairs)
    checked = [r for _, r in pairs if r["actual"]["state"] != "unverified"]
    unchanged = [r for _, r in pairs if not r["other_changes"]]
    return {
        "runs": len(runs),
        "with_removal": sum(bool(r["rows"]) for r in runs.values()),
        "compared": sum(r["compared"] for r in runs.values()),
        "aliases_only": sum(len(r["aliases_only"]) for r in runs.values()),
        "removals": len(pairs),
        "prior_pages": len({(n, r["prior"]) for n, r in pairs}),
        "outcomes": dict(outcomes),
        "clock": dict(Counter(r["clock"] for _, r in pairs)),
        "only_removal": len(unchanged),
        "same_absolute": sum(r["clock"] == "same" for r in unchanged),
        "total_changed": sum(r["old_total"] != r["actual"]["total"] for r in checked),
        "above_fixed_max": sum(r["actual"]["available"] > r["fixed_window"][1] for r in checked),
    }


def collect():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(f.name for f in files) == trajectory_cost.FILES)
    runs, usage, digests = {}, {}, {}
    for f in files:
        data = holmes_io.read_payload(f)
        raw = holmes_io.parse_object(data)
        runs[f.stem] = audit(raw)
        usage[f.name] = {"total_tokens": trajectory_cost.audit(raw)[0]["total_tokens"]}
        digests[f.name] = sha256(data).hexdigest()
    _, checks = review_queue_audit.checked_grades(usage, digests, verify_snapshot=True)
    return {"version": 1, **checks, "summary": summarize(runs), "runs": runs}


_CLOCK = {
    "same": "同一绝对窗",
    "contained": "缩窗",
    "moving": "涉及相对窗",
    "extends": "超出旧窗",
    "unknown": "边界不明",
    "unbounded": "无时间限制",
    "added": "新增时间窗",
}
_FIELDS = {
    "start_time": "起点",
    "end_time": "终点",
    "limit": "上限",
    "filter": "包含",
    "exclude_filter": "排除",
}


def render(data):
    s = data["summary"]
    counts = s["outcomes"]
    lines = [
        "# 取消日志文本条件后，下一次同目标查询返回了什么",
        "",
        (
            f"{s['runs']} 份调查中，{s['compared']} 次日志请求有唯一可比较的上次空页。"
            f"{s['with_removal']} 份调查中的 {s['removals']} 次取消了一项或两项文本条件，"
            f"不包括仅有停用值写法变化的 {s['aliases_only']} 次。"
            f"新回包有 {counts.get('nonempty', 0)} 次非空、{counts.get('empty', 0)} 次为空、"
            f"{counts.get('unverified', 0)} 次无法核实。"
        ),
        "",
        (
            f"只有 {s['only_removal']} 次未改其他参数，其中 {s['same_absolute']} 次使用同一绝对时间窗。"
            f"核实到 {s['total_changed']} 次输入总数变化，{s['above_fixed_max']} 次新结果超过旧行固定时间下的上界。"
            "即使输入行数相同，也不能证明内容未变。"
        ),
        "",
        "| 调查 | 服务 | 归档号 | 去掉 | 其他变动 | 时间窗 | 原输入 | 旧行可留 | 新输入 | 新可用 | 实显 |",
        "|---|---|---|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for name, run in data["runs"].items():
        for row in run["rows"]:
            a = row["actual"]
            changed = "、".join(
                _FIELDS[k] + ("写法" if k in row["inactive_changes"] else "") for k in row["other_changes"]
            )
            clear = "、".join(_FIELDS[k] for k in row["fields"])
            lines.append(
                f"| {name} | {row['service']} | #{row['prior']} → #{row['call']} | {clear} | {changed or '—'} | "
                f"{_CLOCK[row['clock']]} | {row['old_total']} | {log_stages._range(row['fixed_window'])} | "
                f"{a.get('total', '?')} | {a.get('available', '?')} | {a.get('shown', '?')} |"
            )
    lines.extend(
        [
            "",
            (
                "旧行可留只在前一批输入上移除对应的文本条件，冻结当时的时间判断。新可用按实际的新参数和新输入、截断前计。"
                "多容器按工具合计。两次结果并非同一次试验，不能据此算出改动的因果效果或模型采纳率。"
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
        IndexError,
        KeyError,
        AttributeError,
        OSError,
        OverflowError,
        RecursionError,
    ):
        parser.error("cannot verify text-filter comparisons and later observations")
    print(
        json.dumps(report, allow_nan=False, ensure_ascii=False, indent=2)
        if args.json
        else render(report).rstrip()
    )


if __name__ == "__main__":
    main()
