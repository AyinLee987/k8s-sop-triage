"""Retrospective follow-ups of localized actions, never inputs to the locator or a grade."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_comparison, drift_positions, drift_relaxed_rows, redecision
from triage import (
    decision_columns,
    decision_drift,
    decision_filters,
    decision_log_time,
    decision_recovery,
    dispatch_arguments,
    drift_log_followup,
    holmes_io,
    log_funnel,
    log_stages,
    query_arguments,
    query_review,
    table_columns,
    tool_coach,
    tool_evidence,
    tool_retry_context,
    trajectory,
    turn_replay,
)
from triage.redecision import require

_LOG = "fetch_pod_logs"


@dataclass(frozen=True, repr=False)
class Read:
    pos: dict
    name: str
    args: dict
    problem: str | None
    state: str
    reply: dict

    def same_target(self, other):
        # Broad control only. A resource kind does not specify a Kubernetes object.
        if self.name != other.name or self.args.get("namespace") != other.args.get("namespace"):
            return False
        if self.name == _LOG:
            return self.args["pod_name"] == other.args["pod_name"]
        return self.args["kind"].lower() == other.args["kind"].lower()


def _read(pos, request, reply):
    fn = request["function"]
    name = fn["name"]
    if name not in query_review.TOOLS and name != _LOG:
        return None
    args = query_review._object(fn["arguments"])
    plain = reply.get("name") == name and tool_retry_context._plain(request, reply)
    if args is None:
        if not (problem := dispatch_arguments.diagnose(fn)):
            return None
        reason = "unquoted" if problem.quoted else "missing_value"
        bound = plain and (
            tool_coach._log(pos, request, reply) if name == _LOG else query_arguments.visible(request, reply)
        )
        return Read(pos, name, problem.params, reason, "diagnostic" if bound else "unverified", reply)
    if name == _LOG:
        expanded = decision_log_time._expanded(args)
        if not log_stages._request_service(expanded):
            return None
        if decision_log_time._matches(request, reply):
            state = "diagnostic"
        elif log_stages._scope(args):
            state = tool_retry_context._response(request, reply, name, args)
        else:
            state = "unverified"
    else:
        kind = query_review.TOOLS[name]
        if not query_review._valid_query(kind, dict.fromkeys(query_review._FIELDS[kind]) | args):
            return None
        state = tool_retry_context._response(request, reply, name, args)
        # A missing optional argument may preclude generic page comparison
        # while the bound diagnostic still identifies the one indexed column.
        if state == "unverified" and kind == "table" and decision_columns.container_column(request, reply):
            state = "diagnostic"
    return Read(pos, name, args, None, state, reply)


def _changed(before, after):
    return sorted(
        k
        for k in before.keys() | after.keys()
        if k not in before or k not in after or not holmes_io._same_json(before[k], after[k])
    )


def _relation(action, source, other, changed, address):
    """A narrowly edited request still need not have returned the intended evidence."""
    if source.problem == "missing_value" or other.problem:
        return "unknown"
    kind = action["kind"]
    if kind == "invalid_arguments":
        if source.problem == "unquoted" and not changed:
            return "quote_only"
    elif kind == "literal_log_time":
        if sorted(action["fields"]) == changed and log_stages._scope(decision_log_time._expanded(other.args)):
            return "time_only"
    elif kind == "empty_by_construction":
        if changed == ["exclude_filter"] and not other.args.get("exclude_filter"):
            return "clear_exclusion_only"
    elif kind == "invalid_field_selector":
        if changed == ["field_selector"] and not other.args.get("field_selector"):
            return "clear_selector_only"
    elif kind in ("invalid_column_path", "container_index") and (plan := table_columns._columns(source.args)):
        if holmes_io._same_json(other.args, plan[2]):
            return "repair_columns_only"
        if holmes_io._same_json(other.args, plan[3]):
            return "drop_columns"
    elif kind == "repeated_address_access" and changed == ["jq_expr"] and address:
        return "address_projection"
    return "other" if changed else "unchanged"


_NARROW = {
    "quote_only",
    "time_only",
    "clear_exclusion_only",
    "clear_selector_only",
    "repair_columns_only",
    "address_projection",
}


def _text_check(action, source, other):
    """Recheck only visible content. Do not apply an invented time window or a missing value."""
    state, body = turn_replay.visible_body(other.args, other.reply, _LOG)
    require(state == "verified")
    totals = log_funnel.visible_totals(other.args, body)
    facts = {k: totals[k] for k in ("shown", "available")}
    original = decision_log_time._expanded(source.args)
    if source.problem == "missing_value":
        return {**facts, "test": "missing_value"}
    if not (original["filter"] or original["exclude_filter"]):
        return {**facts, "test": "no_condition"}
    test = "as_written"
    if action["kind"] == "empty_by_construction":
        # The two predicates together are impossible. Ask about inclusion separately.
        original["exclude_filter"] = None
        test = "include_only"
    elif source.problem == "unquoted":
        test = "if_quoted"
    removed = drift_relaxed_rows._removed(original, other.args, body, totals)
    if removed is None:
        return {**facts, "test": "unverified"}
    return {**facts, "test": test, "hits": totals["shown"] - len(removed)}


def _peer(action, source, other, addresses):
    pos = other.pos
    if pos["visible_from"] <= source.pos["turn"]:
        phase = "earlier"
    elif pos["turn"] >= source.pos["visible_from"]:
        phase = "later"
    else:
        phase = "parallel"
    changed = _changed(source.args, other.args)
    address = (source.pos["issued"], pos["issued"]) in addresses
    relation = _relation(action, source, other, changed, address)
    row = {**pos, "phase": phase, "state": other.state, "relation": relation}
    if source.problem != "missing_value" and not other.problem:
        row["changed"] = changed
    if other.name == _LOG and other.state == "nonempty":
        row.update(_text_check(action, source, other))
    if address:
        row["address_seen"] = True
    return row


def _predicate(source):
    if source.name != _LOG:
        return None
    if source.problem == "missing_value":
        return "incomplete"
    include = source.args.get("filter")
    if include:
        return "literal_null" if include == "null" else "include"
    return "exclude_only" if source.args.get("exclude_filter") else "none"


def _entry(action, reads, addresses, last):
    source = reads[action["issued"]]
    require(source.pos["turn"] == action["turn"] and source.pos["visible_from"] <= last)
    peers = [
        _peer(action, source, other, addresses)
        for other in reads.values()
        if other is not source and other.same_target(source)
    ]
    after = [r for r in peers if r["phase"] == "later"]
    pages = [r for r in after if r["state"] == "nonempty"]
    narrow = [r for r in pages if r["relation"] in _NARROW and source.state in ("empty", "diagnostic")]
    hits = [r for r in pages if r.get("hits")]
    return {
        **source.pos,
        "kind": action["kind"],
        "origin": source.state,
        "predicate": _predicate(source),
        "tool": "log" if source.name == _LOG else query_review.TOOLS[source.name],
        "opportunity": source.pos["visible_from"] < last,
        "peers": peers,
        "first_query": decision_filters._first(after, "turn"),
        "first_rows": decision_filters._first(pages, "visible_from"),
        "first_narrow": decision_filters._first(narrow, "visible_from"),
        "first_text": decision_filters._first(hits, "visible_from"),
    }


def _link_verified(row, action, first, errors):
    """Attach evidence only to the originating request, never to another issue in the batch."""
    n, t = row["issued"], row["turn"]
    require(n == action["issued"] and t == action["turn"])
    require(action["verified_from"] == t + int(action["verified_by"] == "reply"))
    row.update(
        verified_by=action["verified_by"],
        verified_from=action["verified_from"],
        first_batch=t == first,
        immediate=[p["issued"] for p in row["peers"] if p["turn"] == row["visible_from"]],
    )
    error = errors.get(n)
    if not error:
        return
    require(error["turn"] == t and error["visible_from"] == row["visible_from"])
    proof = error.get("followup")
    if not proof:
        return
    # bind() will check every peer against its actual archive slot. A proof
    # outside this set must not borrow another page's successful validation.
    by_id = {p["issued"]: p for p in row["peers"]}
    for number in proof["issued"]:
        page = by_id[number]
        require(page["phase"] == "later" and page["state"] == "nonempty")
        require(page["visible_from"] == proof["visible_from"])
    row["single_page"] = proof


def inspect(history, *, verified=False):
    # The locator finishes before any post-hoc comparisons. Only complete investigations here.
    view = decision_drift.locate(history, compacted=False)
    require(view and view["last"] == "answer")
    if verified:
        from scripts import drift_receipts

        drift_receipts.check(history, view)
        actions = decision_drift.verified_actions(view)
        errors = {e["issued"]: e for e in view["errors"]}
    else:
        actions = [a for a in decision_drift.actions(view) if decision_drift.locally_checkable(a)]
    arrivals = tool_coach._arrivals(history, latest_only=False)
    require(len(arrivals) == view["calls"])
    reads = {p["issued"]: r for p, req, reply in arrivals if (r := _read(p, req, reply))}
    addresses = set()
    if any(a["kind"] == "repeated_address_access" for a in actions):
        for origin, page, fields, missing, _ in decision_recovery._endpoints(history, arrivals):
            if "addresses" in fields and not missing and page["turn"] >= origin["visible_from"]:
                addresses.add((origin["issued"], page["issued"]))
    ids = {p["issued"]: req["id"] for p, req, _ in arrivals}
    answer = history[-1]["content"]
    rows = []
    for action in actions:
        n = action["issued"]
        if n is None:
            rows.append(
                {"turn": action["turn"], "issued": None, "kind": action["kind"], "opportunity": False}
            )
            continue
        row = _entry(action, reads, addresses, view["turns"])
        if verified:
            _link_verified(row, action, actions[0]["turn"], errors)
        row["id_literal"] = ids[n] in answer
        rows.append(row)
    return {
        "submitted": view["turns"],
        "readable": bool(trajectory.parse_report({"result": answer})),
        "rows": rows,
    }


def audit(history, archive, *, verified=False):
    result = bind(history, archive, inspect(history, verified=verified))
    if verified:
        from scripts import drift_metadata_links

        drift_metadata_links.attach(history, archive, result["rows"])
    return result


def _bind_log_expansion(req, reply, saved):
    """Verify the pinned defaults on a time failure or a displayed follow-up page."""
    params = query_review._object(req["function"]["arguments"])
    result = saved["result"]
    if (
        not params
        or result.get("status") not in ("success", "error")
        or not isinstance(result.get("params"), dict)
    ):
        return False
    effective = log_stages.log_parameters(params)
    legacy = result["params"].keys() - params.keys() <= {"exclude_filter"}
    # A general audit also binds peers with e.g. unsupported regexes.
    # Only a newly usable page needs the stricter expansion on this path.
    if legacy and (
        result["status"] != "success"
        or params.keys() == effective.keys()
        or not log_stages.extended_display_window(effective)
        or not drift_log_followup._page(params, req, reply)
    ):
        return False
    # An expansion must be complete in BOTH channels. Do not relax request
    # equality in repeat detection, or accept an unverified partial echo.
    require(query_arguments.receipt_consistent(saved, req, reply))
    require(log_stages._request_service(effective) and holmes_io._same_json(effective, result["params"]))
    issue, body = tool_evidence.unpack(
        reply.get("content"), effective, req["id"], _LOG, require_echo=True, exact_echo=True
    )
    require(not issue)
    if result["status"] == "error":
        error = decision_log_time._ERROR
        require(decision_log_time._matches(req, reply))
        require(result.get("error") == error and result.get("data") in (None, ""))
        require(all(tool_evidence.agrees_with_error(entry, error) for entry in (saved, result, reply)))
        return True
    if not legacy:
        require(drift_log_followup._page(params, req, reply))
    require(not tool_evidence.result_problem(saved, effective, message=reply))
    require(isinstance(result.get("data"), str))
    require(body == result["data"].replace("\r\n", "\n"))
    return True


def bind(history, archive, record, additional=()):
    """Verify all original and comparison receipts before interpreting observations."""
    slots, _ = drift_positions.positions(history, archive)
    checked = set(additional)
    require(all(type(n) is int and 0 < n <= len(slots) for n in checked))
    for row in record["rows"]:
        if row["issued"] is None:
            continue
        for event in (row, *row["peers"]):
            n = event["issued"]
            checked.add(n)
            event["archive"] = slots[n - 1]
    if checked:
        order, _ = dispatch_comparison._freeze(history, static_checks=True)
        raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
        # The client records {} and an outer success on malformed table/jq requests.
        # Bind that specific diagnostic separately. Normal query checks require valid JSON.
        requests, replies = holmes_io.completed_tools(history)
        usual = []
        for n in sorted(checked):
            key = order[n - 1][0]
            req, reply, saved = requests[key], replies[key], archive[slots[n - 1] - 1]
            fn = req["function"]
            if fn["name"] in query_review.TOOLS and query_review._object(fn["arguments"]) is None:
                require(query_arguments.receipt_consistent(saved, req, reply))
                require(query_arguments.confirmed(req, reply, saved))
            elif fn["name"] == _LOG and _bind_log_expansion(req, reply, saved):
                continue
            else:
                usual.append(n)
        dispatch_comparison._check_originals(
            raw, history, {key: slots[i] for i, (key, _, _) in enumerate(order)}, order, usual
        )
    return record


def count(record):
    tools = [r for r in record["rows"] if r["issued"] is not None]
    later = [p for r in tools for p in r["peers"] if p["phase"] == "later" and p["state"] == "nonempty"]
    counts = Counter(
        investigations=1,
        readable=int(record["readable"]),
        flagged=int(bool(record["rows"])),
        terminal=len(record["rows"]) - len(tools),
        tools=len(tools),
        nonempty_links=len(later),
        distinct_later_pages=len({p["issued"] for p in later}),
    )
    for r in tools:
        counts["origin_" + r["origin"]] += 1
        counts["opportunity"] += int(r["opportunity"])
        counts["id_literal"] += int(r["id_literal"])
        for key in ("first_query", "first_rows", "first_narrow", "first_text"):
            counts[key] += int(bool(r[key]))
    return counts


def _evidence_counts(rows):
    counts = Counter()
    pages = set()
    turns = set()
    for row in rows:
        if row["issued"] is None:
            continue
        turns.add(row["turn"])
        proof = row.get("single_page")
        state = proof["state"] if proof else "unconfirmed"
        counts.update([row["verified_by"], state])
        counts["immediate"] += int(bool(row["immediate"]))
        if row["first_batch"]:
            counts["first_actions"] += 1
            counts["first_immediate"] += int(bool(row["immediate"]))
            counts["first_with_later"] += int(bool(row["first_query"]))
            counts["first_with_rows"] += int(bool(row["first_rows"]))
            counts["first_" + state] += 1
        if proof:
            pages.update(proof["issued"])
            counts["page_links"] += len(proof["issued"])
    counts["distinct_pages"] = len(pages)
    counts["batches"] = len(turns)
    counts["runs_with_issues"] = int(bool(turns))
    return counts


def collect(*, verified=False):
    summary, records = Counter(), {}
    evidence, cross = Counter(), Counter()
    for label, history, archive in redecision.histories():
        record = audit(history, archive, verified=verified)
        summary.update(count(record))
        if verified:
            from scripts import drift_metadata_links

            evidence.update(_evidence_counts(record["rows"]))
            cross.update(drift_metadata_links.counts(record["rows"]))
        if record["rows"]:
            records[label] = record
    result = {"counts": dict(summary), "records": records}
    if verified:
        result["evidence"] = dict(evidence)
        result["cross_tool"] = dict(cross)
    return result


_LABELS = {
    "invalid_arguments": "JSON 参数",
    "literal_log_time": "时间参数",
    "invalid_column_path": "表格列",
    "metadata_path": "标签或注解取值路径",
    "invalid_field_selector": "字段选择器",
    "repeated_address_access": "重复读取地址字段",
    "empty_by_construction": "筛选互斥",
    "median_conflict": "中位数",
    "address_index": "地址字符串取字段",
    "nested_port_iteration": "在端点内遍历端口",
    "container_index": "第二个普通容器下标越界",
}


def _page_result(r, page):
    if page["issued"] in r["first_narrow"]:
        return "仅补引号" if r["kind"] == "invalid_arguments" else "只改指定项"
    if page["relation"] == "drop_columns":
        return "删掉了原列"
    if r["predicate"] == "incomplete":
        return "原值缺失"
    if page["relation"] == "unchanged":
        return "参数未变"
    if not r["predicate"]:
        return "另改了查询" if page.get("changed") else "改动未核实"
    if r["predicate"] == "none":
        return "原请求无文本条件"
    if not page.get("hits"):
        return "可核行未命中" if "hits" in page else "条件不可核"
    tag = {"literal_null": "含 null", "exclude_only": "仅通过排除", "include": "含原词"}[r["predicate"]]
    return tag + ("，另改参数" if page.get("changed") else "")


def _outcome(r, by_id):
    if r["issued"] is None:
        return "已提交"
    if not r["first_query"]:
        return "未见同范围后查" if r["opportunity"] else "只剩提交"
    if not r["first_rows"]:
        states = {"empty": "空页", "diagnostic": "错误", "unverified": "不可核"}
        return "、".join(sorted({states[p["state"]] for p in r["peers"] if p["phase"] == "later"}))
    # Only describe the displayed pages. Different queries can tie on their first visible turn.
    ids = r["first_rows"]
    if len(ids) == 1:
        return _page_result(r, by_id[ids[0]])
    return "，".join(f"#{n} {_page_result(r, by_id[n])}" for n in ids)


def _timed(row, by_id, field, when):
    ids = row.get(field, [])
    return _ids(ids) + (f"（{by_id[ids[0]][when]}）" if ids else "")


def _ids(numbers):
    return "、".join(f"#{n}" for n in numbers) or "—"


def _evidence_lines(report):
    from scripts.decision_drift import _field_names, _observed

    c = Counter(report["evidence"])
    lines = [
        "## 哪些原请求能在后一页核实字段？",
        "",
        (
            f"{c['draft']} 项有草稿依据，另 {c['reply']} 项依赖回包。"
            f"首次问题共涉及 {c['runs_with_issues']} 份、{c['first_actions']} 项，保留同轮并列。"
            f"其中 {c['first_immediate']} 项下一轮就又查，{c['first_with_rows']} 项后查有数据。"
            f"按单页核实，首批字段齐全 {c['first_full']} 项，部分 {c['first_partial']} 项。"
        ),
        (
            f"在受支持的单页核对中，字段齐全 {c['full']} 项，部分 {c['partial']} 项，"
            f"尚未核实 {c['unconfirmed']} 项。{c['page_links']} 次关联来自 {c['distinct_pages']} 个不同回包。"
        ),
        "",
        (
            "首批指调查中最早出问题的发出轮。紧接后查只列原回包到齐后下一轮发出的同工具宽范围请求。"
            "只改指定项沿用旧的参数比较。证据按单页缺项最少、再按最早可见选取，不拼接。"
            "仅核实支持的切片投影或按原参数补引号后返回的日志。"
            "没有证据也可能是换了工具、超出支持范围或没有机会再查。不能从后查推断作者认错或故障恢复。"
        ),
        "",
        "| 调查 | 原动作 | 首批 | 依据 | 紧接后查 | 证据页（可见轮） | 核实范围 |",
        "|---|---|---|---|---|---|---|",
    ]
    for label, record in sorted(report["records"].items()):
        for row in record["rows"]:
            if row["issued"] is None:
                continue
            proof = row.get("single_page")
            evidence, description = "—", "未核实"
            if proof:
                evidence = f"{_ids(proof['issued'])}（{proof['visible_from']}）"
                description = _observed(proof)
                if proof["state"] == "full" and "logs" not in proof["fields"]:
                    description += "已见" + _field_names(proof["fields"]) + "。"
            cells = [
                label,
                f"#{row['issued']}（{row['turn']}）",
                "是" if row["first_batch"] else "否",
                {"draft": "草稿", "reply": "回包"}[row["verified_by"]],
                _ids(row["immediate"]) if row["opportunity"] else "直接交卷",
                evidence,
                description,
            ]
            lines.append("| " + " | ".join(cells) + " |")
    return lines


def render(report):
    c = report["counts"]
    lines = [
        "# 哪一步走偏，后来查到了什么？",
        "",
        (
            f"在 {c['investigations']} 份学习记录中，有 {c['tools']} 次工具问题。"
            f"收到回包后，{c['first_query']} 次又查同一范围，{c['first_rows']} 次有数据，"
            f"{c['first_narrow']} 次只修指定处就拿到了数据。另有 {c['terminal']} 次终稿问题。"
        ),
        "",
        (
            "编号按发出顺序。轮次写在括号内，后查按发出轮，非空页按第一次能看到它的轮次。"
            "同范围指同工具、同命名空间内的同名 Pod 或同种资源。先前和并行的查询不算后查。"
            "表格转用 jq 不在同工具统计中，非空表也不保证取到目标字段。"
        ),
        "",
        "| 调查 | 原动作 | 问题 | 首次后查 | 首次非空 | 首次非空页核对 | 首次只改指定项且非空 |",
        "|---|---|---|---|---|---|---|",
    ]
    matched = []
    for label, record in sorted(report["records"].items()):
        for row in record["rows"]:
            n = row["issued"]
            action = (f"#{n}" if n else "提交") + f"（{row['turn']}）"
            by_id = {p["issued"]: p for p in row.get("peers", [])}
            cells = [label, action, _LABELS[row["kind"]]]
            cells.append(_timed(row, by_id, "first_query", "turn"))
            cells.append(_timed(row, by_id, "first_rows", "visible_from"))
            cells.append(_outcome(row, by_id))
            cells.append(_timed(row, by_id, "first_narrow", "visible_from"))
            lines.append("| " + " | ".join(cells) + " |")
            if ids := row.get("first_text"):
                prior = [p["issued"] for p in by_id.values() if p["phase"] != "later" and p.get("hits")]
                pages = "、".join(f"#{i} 的 {by_id[i]['hits']}/{by_id[i]['shown']} 行" for i in ids)
                kind = {"include": "包含词", "exclude_only": "仅排除", "literal_null": "字面 null"}[
                    row["predicate"]
                ]
                matched.append(f"| {label} #{n} | {kind} | {pages} | {_ids(prior)} |")
    if matched:
        lines.extend(
            [
                "",
                "## 哪些后页满足了原来的文本条件？",
                "",
                (
                    "只统计已展示的行，列出第一批有符合行的后页。没写引号的值按补引号后的字面词比较。"
                    "包含与排除互斥时，只核包含词。早先或并行也有符合行，不能据此判断是否同一笔请求。"
                    "这里未核对时间窗等价性，无法判断原作者是否发现了错误。"
                ),
                "",
                "| 调查及原动作 | 条件 | 首次有符合行的后页 | 早先或并行也有符合行 |",
                "|---|---|---|---|",
                *matched,
            ]
        )
    if "evidence" in report:
        lines.extend(["", *_evidence_lines(report)])
    if report.get("cross_tool"):
        from scripts import drift_metadata_links

        lines.extend(["", *drift_metadata_links.render(report)])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument(
        "--verified",
        action="store_true",
        help="Include reply-verified actions and later single-page evidence",
    )
    args = parser.parse_args()
    try:
        if args.markdown:
            sys.stdout.reconfigure(encoding="utf-8")
        report = collect(verified=args.verified)
        print(render(report) if args.markdown else json.dumps(report, allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - fail closed on private archives
        raise SystemExit("Cannot verify action follow-ups.") from None
