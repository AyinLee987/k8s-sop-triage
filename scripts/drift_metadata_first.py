"""First later same-resource requests after verified metadata mistakes. No intent inference or dispatch."""

from __future__ import annotations

import json
from collections import Counter

from scripts import (
    drift_followup,
    drift_metadata_followup,
    drift_metadata_projection,
    drift_prefix_metadata,
    redecision,
)
from triage import decision_drift, query_review, tool_coach, tool_retry_context
from triage.redecision import require


def _requests(messages):
    turn = issued = 0
    for message in messages:
        if message["role"] != "assistant":
            continue
        turn += 1
        for request in message.get("tool_calls") or []:
            issued += 1
            fn = request["function"]
            if tool := query_review.TOOLS.get(fn["name"]):
                args = query_review._object(fn["arguments"])
                if args and tool_retry_context._plain(request, {}):
                    yield turn, issued, tool, args


def _first(messages, source, receipts):
    peers = []
    for turn, issued, tool, args in _requests(messages):
        if turn < source.pos["visible_from"]:
            continue
        if peers and turn != peers[0]["turn"]:
            break
        if any(source.args.get(k) != args.get(k) for k in ("namespace", "kind")):
            continue
        item = {"turn": turn, "issued": issued, "tool": tool}
        changes = [k for k in ("label_selector", "field_selector") if source.args.get(k) != args.get(k)]
        item["changed_selectors"] = changes
        if tool == "table":
            item["table_filter"] = bool(args.get("filter_pattern"))
        else:
            item["projection"] = drift_metadata_projection.projection(args)
        # Pick the first batch by issue time. Do not skip a missing or malformed reply.
        if arrival := receipts.get(issued):
            read = drift_followup._read(*arrival)
            state = read.state if read and not read.problem else "unverified"
            item.update(visible_from=arrival[0]["visible_from"], state=state)
            if tool == "jq" and state == "nonempty" and (facts := drift_metadata_followup._values(read)):
                item["values"] = facts
        peers.append(item)
    return peers


def trace(messages, checks):
    """Recheck each origin. A same-kind observation does not imply a correction."""
    origins = {(c["turn"], c["issued"]) for c in checks if c["kind"] == "metadata_path"}
    if not origins:
        return []
    receipts = {
        pos["issued"]: (pos, req, reply)
        for pos, req, reply in tool_coach._arrivals(messages, latest_only=False)
    }
    rows = []
    for t, n in sorted(origins):
        if n not in receipts:
            continue
        pos, req, reply = receipts[n]
        if pos["turn"] != t or drift_metadata_followup._issue(pos, req) != "metadata_path":
            continue
        source = drift_followup._read(pos, req, reply)
        if not source or source.problem or source.state not in ("empty", "nonempty"):
            continue
        namespace = source.args.get("namespace")
        if not decision_drift._namespace(namespace) or namespace == "null":
            continue
        rows.append(
            {
                **pos,
                "resource": source.args["kind"],
                "table_filter": bool(source.args.get("filter_pattern")),
                "peers": _first(messages, source, receipts),
            }
        )
    return rows


def queries(messages, checks):
    """Draft comparisons and their individual receipts, separate from confirmed evidence."""
    return [
        {
            "prior_turn": source["turn"],
            "prior_issued": source["issued"],
            "prior_visible_from": source["visible_from"],
            "resource": source["resource"],
            "original_filter": source["table_filter"],
            **peer,
        }
        for source in trace(messages, checks)
        for peer in source["peers"]
    ]


def through(queries, turn):
    """Remove every future observation before comparing with a separately truncated history."""
    for q in queries:
        if q["turn"] > turn:
            continue
        if q.get("visible_from", turn) > turn:
            yield {k: v for k, v in q.items() if k not in ("visible_from", "state", "values")}
        else:
            yield q


def describe(q):
    replica = q["resource"] == "replicasets"
    name = " ReplicaSet 顶层发布序号" if replica else "切片服务标签"
    text = f"第 {q['turn']} 轮首次再查同类资源，#{q['issued']} "
    if proj := q.get("projection"):
        text += {
            "map": "请求读取 ReplicaSet 全部注解" if replica else "请求读取切片全部标签",
            "key": f"请求读取{name}",
            "not_projected": f"未输出{name}",
            "unknown": f"是否读取{name}仍未知",
        }[proj["target"]]
        if proj.get("selected"):
            text += "，另按对象名筛选"
    else:
        text += "仍用表格，目标列需单独核对"
        if q["table_filter"]:
            text += "，新表有整行筛选"
    for k in q["changed_selectors"]:
        text += "，更改了" + {"label_selector": "标签选择器", "field_selector": "字段选择器"}[k]
    if q["original_filter"]:
        text += "，原表有整行筛选"
    if "state" not in q:
        return text + "。尚未看到回包。"
    if facts := q.get("values"):
        status = "读到了非空值" if facts["nonblank"] else "未见非空目标值"
    else:
        status = {
            "nonempty": "返回了数据",
            "empty": "返回空结果",
            "unverified": "回包未核实",
            "diagnostic": "返回工具诊断",
        }[q["state"]]
    return text + f"。第 {q['visible_from']} 轮{status}。"


def audit(history, archive):
    report = decision_drift.locate(history, compacted=False)
    require(report and report["last"] == "answer")
    first = decision_drift.first_verified(report)
    rows = trace(history, first)
    require(len(rows) == sum(v["kind"] == "metadata_path" for v in first))
    if not rows:
        return []
    pages = drift_prefix_metadata.trace(history, first)
    for row in rows:
        eligible = [p for p in pages if p["prior_issued"] == row["issued"]]
        earliest = min((p["turn"] for p in eligible), default=None)
        row["first_values"] = [p["issued"] for p in eligible if p["turn"] == earliest]
    return drift_followup.bind(history, archive, {"rows": rows}, additional=[p["issued"] for p in pages])[
        "rows"
    ]


def counts(rows):
    total = Counter(origins=len(rows))
    for row in rows:
        peers = row["peers"]
        visible = set(row["first_values"])
        total.update(
            with_peer=int(bool(peers)),
            requests=len(peers),
            tied=int(len(peers) > 1),
            changed_selectors=int(any(p["changed_selectors"] for p in peers)),
            first_value=int(any(p["issued"] in visible for p in peers)),
            any_value=int(bool(visible)),
        )
        for p in peers:
            total["requests_" + p["state"]] += 1
            if "projection" in p:
                target = p["projection"]["target"]
                total["requests_" + target] += 1
                if target == "not_projected" and not p["changed_selectors"]:
                    total["requests_same_selectors_not_projected"] += 1
    return total


def collect():
    records = {}
    total = Counter()
    for label, history, archive in redecision.histories():
        total["runs"] += 1
        if rows := audit(history, archive):
            records[label] = rows
            total.update(counts(rows))
    return {"counts": total, "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify first metadata queries.") from None
