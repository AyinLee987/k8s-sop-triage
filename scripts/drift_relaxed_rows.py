"""Hold each later displayed log excerpt fixed, then restore only the earlier text filters.

All positions exposed as issued are derived from the wire calls. Historical
comparison inputs use archive positions. Never join the two ordinals directly.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_request_links, log_relaxation_followup, redecision
from triage import (
    decision_recovery,
    log_preview,
    log_retry_bounds,
    log_selection,
    query_review,
    tool_coach,
)
from triage.redecision import require


def _rule(params):
    if any(
        text and not log_retry_bounds._literals(text) for text in (params["filter"], params["exclude_filter"])
    ):
        return None
    include, exclude = (decision_recovery._literal(params[k]) for k in ("filter", "exclude_filter"))

    def keeps(line):
        return (not include or include.search(line) is not None) and (
            not exclude or exclude.search(line) is None
        )

    return keeps


def _removed(before, after, body, actual):
    old, new = _rule(before), _rule(after)
    if old is None or new is None:
        return None
    text, footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    lines = text.splitlines()
    if not footer or len(lines) != actual["shown"] or not lines:
        return None
    removed = set()
    for number, line in enumerate(lines, 1):
        content = log_selection._content(line, actual["multiple_containers"], after["pod_name"])
        if content is None or not new(content):
            return None
        if not old(content):
            removed.add(number)
    return removed


def _references(row, links, removed):
    """A number collision across namespaces is not evidence of a link."""
    linked, collisions = [], []
    for query in links:
        source = query.get("source")
        if not source:
            continue
        if source["issued"] != row["issued"]:
            if source["issued"] == row["archive"]:
                collisions.append(query["issued"])
            continue
        require(row["visible_from"] == source["visible_from"] <= query["turn"])
        require(1 <= source["line"] <= row["shown"])
        linked.append(
            {
                "turn": query["turn"],
                "issued": query["issued"],
                "line": source["line"],
                "would_hide": source["line"] in removed if removed is not None else None,
            }
        )
    return {"links": linked, "ordinal_collisions": collisions}


def audit(history, archive):
    raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
    selected = log_relaxation_followup.audit(raw)
    _, queries = drift_request_links.audit(history, archive)
    arrivals = {req["id"]: (pos, req) for pos, req, _ in tool_coach._arrivals(history, latest_only=False)}
    require(len(arrivals) == len(archive))
    rows = []
    for item in selected["rows"]:
        prior = archive[item["prior"] - 1]
        current = archive[item["call"] - 1]
        start, old = arrivals[prior["tool_call_id"]]
        pos, req = arrivals[current["tool_call_id"]]
        first, second = [query_review._object(c["function"]["arguments"]) for c in (old, req)]
        require(start["visible_from"] == item["prior_visible"] <= pos["turn"] == item["turn"])
        outcome = item["actual"]
        require(outcome["state"] in ("empty", "nonempty"))
        row = {
            "prior_issued": start["issued"],
            "prior_archive": item["prior"],
            "prior_visible": start["visible_from"],
            "issued": pos["issued"],
            "archive": item["call"],
            "turn": pos["turn"],
            "visible_from": pos["visible_from"],
            "only_removal": not item["other_changes"],
            "clock": item["clock"],
            "fields": item["fields"],
            "old_total": item["old_total"],
            "new_total": outcome["total"],
            "shown": outcome["shown"],
            "available": outcome["available"],
            "multiple_containers": outcome["multiple_containers"],
        }
        if outcome["state"] == "nonempty":
            removed = _removed(first, second, current["result"]["data"], outcome)
            row["would_hide"] = None if removed is None else len(removed)
            row.update(_references(row, queries, removed))
        rows.append(row)
    return rows


def collect():
    records = {}
    counts = Counter()
    for label, history, archive in redecision.histories():
        rows = audit(history, archive)
        counts["runs"] += 1
        if rows:
            records[label] = rows
        for row in rows:
            counts["contrasts"] += 1
            counts["positions_differ"] += int(
                row["archive"] != row["issued"] or row["prior_archive"] != row["prior_issued"]
            )
            if not row["shown"]:
                counts["empty"] += 1
                continue
            counts.update(
                nonempty=1, links=len(row["links"]), ordinal_collisions=len(row["ordinal_collisions"])
            )
            if row["would_hide"] is None:
                counts["unverified"] += 1
                continue
            counts.update(
                verified=1,
                shown=row["shown"],
                hidden=row["would_hide"],
                none_hidden=int(not row["would_hide"]),
                all_hidden=int(row["shown"] == row["would_hide"]),
            )
    return {"counts": dict(counts), "records": records}


def _label(number, archive):
    return f"#{number}" if number == archive else f"#{number}（归档 #{archive}）"


def render(report):
    c = Counter(report["counts"])
    lines = [
        "# 日志重查时，旧条件会挡住哪些行？",
        "",
        (
            f"共 {c['contrasts']} 组重查。{c['positions_differ']} 组至少一个发出号和归档号不同。"
            "以下按发出号引用，括号中列出有差异的归档号。各轮次均按助手决策计。"
        ),
        "",
        (
            f"后一次查询仍为空的有 {c['empty']} 组。另有 {c['verified']} 组能逐行核实，"
            f"显示 {c['shown']} 行，恢复原来的文本条件会挡住其中 {c['hidden']} 行。"
            + (f"另有 {c['unverified']} 组非空页无法核实。" if c["unverified"] else "")
        ),
        "",
        (
            "只复算后来显示的行。旧输入可能不同，同样的相对时间也会随查询时间移动。"
            "跨页可能重复，行数不能当作请求数。"
        ),
        "",
        "| 调查 | 原调用 | 看到空页 | 重查轮 | 重查调用 | 看到回包 | 参数变化 | 旧条件会挡住 / 实显 |",
        "|---|---|---:|---:|---|---:|---|---:|",
    ]
    warnings = []
    for label, records in sorted(report["records"].items()):
        for row in sorted(records, key=lambda r: r["issued"]):
            first = _label(row["prior_issued"], row["prior_archive"])
            second = _label(row["issued"], row["archive"])
            hidden = row.get("would_hide")
            outcome = (
                "仍为空"
                if not row["shown"]
                else ("无法核实" if hidden is None else f"{hidden} / {row['shown']}")
            )
            change = "只撤文本条件" if row["only_removal"] else "还改了其他参数"
            lines.append(
                f"| {label} | {first} | {row['prior_visible']} | {row['turn']} | {second} | "
                f"{row['visible_from']} | {change} | {outcome} |"
            )
            if collided := row.get("ordinal_collisions"):
                targets = "、".join(f"#{n}" for n in collided)
                warnings.append(
                    f"- {label} 的 {targets} 引用发出 #{row['archive']}，与这里的 {second} 是不同调用。"
                )
    lines += [
        "",
        "## 后续请求号筛选",
        "",
        (
            f"按调用 ID 和可见行定位，能直接关联的后续筛选共 {c['links']} 次。"
            f"若混用两套编号，可能误连 {c['ordinal_collisions']} 次。"
            "未关联不能说明 Agent 没用过这一页。"
        ),
        *(["", *warnings] if warnings else []),
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument(
        "--markdown", action="store_true", help="Show issued and differing archive positions side by side"
    )
    args = cli.parse_args()
    try:
        data = collect()
        if args.markdown:
            sys.stdout.reconfigure(encoding="utf-8")
            print(render(data))
        else:
            print(json.dumps(data, allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - never display input data after a failed binding
        raise SystemExit("Could not verify an archived log comparison.") from None
