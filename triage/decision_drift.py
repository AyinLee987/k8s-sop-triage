"""Locate a demonstrable local contradiction in a pending Holmes decision.

A tool exception is an observation, not a verdict. Coordinates are one-based
assistant turns and issue numbers (never archive positions). No score, future
reply, model text or inferred intent is needed to select an action.
"""

from __future__ import annotations

import re

from triage import (
    decision_columns,
    decision_endpoints,
    decision_filters,
    decision_log_scope,
    decision_log_time,
    decision_metadata,
    decision_review,
    decision_scope,
    decision_selectors,
    decision_series,
    decision_status,
    decision_terminal,
    decision_windows,
    dispatch_arguments,
    dispatch_review,
    endpoint_retry,
    holmes_io,
    log_envelope,
    log_filter_guard,
    log_stages,
    query_review,
    table_dispatch,
)

_require = dispatch_review._require

# A detached first-review placeholder must never serve as an original receipt.
_OMITTED_LOG = "【自查副本省略旧日志】此处省略了旧日志回包。原请求及回包位置保留。"
_BATCH_BOUNDARY = "【当批复核副本】较早的工具批次已省略，不能判断此前发生了什么。"

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

REASONS = {
    "empty_by_construction": (
        "保留条件命中的每一行也都会被排除。",
        "先核对要保留的内容，再改筛选。仅延长时间窗没有用。",
    ),
    "repeated_address_access": (
        "同范围查询已证明地址是字符串。这一步再次把地址当对象读取。",
        "直接读取地址字符串，保留要查的其他字段。",
    ),
    "median_conflict": (
        "报告写的中位数与同一份答复列出的样本不一致。",
        "先核对样本来源，再核算中位数。不要据此改动故障服务。",
    ),
    "scope_conflict": (
        "把一项失败列为次因，又明确说它对主诉的延迟贡献为零。",
        "请分开核对失败和延迟。核实监控窗口和共同依赖，现有证据不足以确认延迟贡献为零。",
    ),
}


def _location(turn, issued, kind, prior, **facts):
    return {"turn": turn, "issued": issued, "kind": kind, "prior": list(prior), **facts}


def _namespace(name):
    return isinstance(name, str) and _LABEL.fullmatch(name) is not None


def _impossible_log(fn):
    # Do not apply a hypothetical quote repair. Only the filters of the
    # actual draft matter. Neither a service inventory nor a live read is needed.
    sent = query_review._object(fn["arguments"])
    if not sent or not sent.get("filter") or not sent.get("exclude_filter"):
        return False
    # Only the draft proof uses these defaults. Echoes and later pages
    # still require their own independently verified arguments.
    params = {"start_time": None, "end_time": None, "limit": None, **sent}
    return (
        log_stages._request_fields(params)
        and _namespace(params["namespace"])
        and all(_LABEL.fullmatch(label) for label in params["pod_name"].split("."))
        and log_stages._valid_window(params)
        and log_filter_guard._classify_filters(params) == "contradiction"
    )


def _endpoint_checks(prefix, turn, issued, prior, port_checks, address_checks, changes):
    for req in prefix[-1]["tool_calls"]:
        n = issued[req["id"]]
        action = endpoint_retry._request(req, n, turn, observe=True)
        if not action or not decision_endpoints.scoped(action):
            continue
        if address := decision_endpoints.address_draft(action):
            address_checks.append(address)
        row = endpoint_retry._decision(action, prior)
        sources = decision_endpoints.controls(action, row, prior)
        if draft := decision_endpoints.draft(action, sources):
            port_checks.append(draft)
        if change := decision_endpoints.address_change(action, row, sources):
            changes[n] = change
        if not sources or not address:
            continue
        controls = row["controls"]
        if row["risks"] == ["address_index"]:
            repeated = set(controls).issubset(row["previous_errors"])
        else:
            # previous_errors pools different fields. A port failure is not
            # evidence that the previous access to an address failed.
            repeated = (
                address["nested_ports"]
                and row["risks"] in (["address_index", "port_iteration"], ["address_index", "port_missing"])
                and {req.call for req, _ in sources} == set(controls)
                and all(obs.get("address_state") == "exact" for _, obs in sources)
            )
        if repeated:
            yield _location(turn, n, "repeated_address_access", controls)


def _syntax(fn, turn, number):
    """Use only agreed tools and nonblank raw JSON, never an imagined replacement."""
    name, text = fn["name"], fn["arguments"]
    if name not in query_review.TOOLS and name != "fetch_pod_logs":
        return None
    if not text.strip() or not (position := log_envelope.syntax_location(text)):
        return None
    result = _location(turn, number, "invalid_arguments", [], line=position[0], column=position[1])
    if problem := dispatch_arguments.diagnose(fn):
        key = problem.key if name == "fetch_pod_logs" else problem.field
        if key in dispatch_arguments._FIELDS:
            result["field"] = key
            result["problem"] = "unquoted" if problem.quoted else "missing_value"
    return result


def issues(step):
    """All directly verifiable issues at ONE decision, retaining simultaneous choices."""
    return sorted([*step["events"], *step["syntax"]], key=lambda item: item["issued"] or 0)


def issues_with_time(step):
    """Keep the original diagnostic series independently reproducible."""
    found = issues(step) + decision_log_time.actions(step.get("time_checks", ()))
    return sorted(found, key=lambda item: item["issued"] or 0)


def column_actions(record):
    return [
        {k: v for k, v in item.items() if k != "stage"}
        for item in record.get("column_checks", ())
        if item["stage"] == "draft"
    ]


def actions(record):
    """Use on either a single step or an investigation. Preserve all ties."""
    tables = decision_selectors.combine(column_actions(record), record.get("selector_checks", ()))
    by_key = {(item["turn"], item["issued"]): item for item in tables}
    for row in record.get("metadata_checks", ()):
        key = row["turn"], row["issued"]
        by_key[key] = {**by_key[key], "metadata": row["metadata"]} if key in by_key else row
    found = [*issues_with_time(record), *by_key.values()]
    return sorted(found, key=lambda e: (e["turn"], e["issued"] or 0))


def locally_checkable(action):
    """Verify one draft constraint, not the correctness of the resulting diagnosis.

    New findings require review unless explicitly supported here. A secondary
    explanation may legitimately cover a different symptom from the main one.
    """
    return action["kind"] in {
        "invalid_arguments",
        "invalid_field_selector",
        "invalid_column_path",
        "metadata_path",
        "literal_log_time",
        "empty_by_construction",
        "repeated_address_access",
        "median_conflict",
    }


def _unique_verified(found):
    # Sort by the ORIGINAL decision, not by arrival. A confirmed repeated
    # access may also have been provably wrong before it was dispatched.
    kept = {}
    for item in sorted(found, key=lambda e: (e["turn"], e["issued"] or 0, e["verified_from"])):
        kept.setdefault((item["turn"], item["issued"]), item)
    return list(kept.values())


def verified_actions(record):
    """Local evidence only, from an analyzer-produced step or complete report."""
    found = [
        {**item, "verified_from": item["turn"], "verified_by": "draft"}
        for item in actions(record)
        if locally_checkable(item)
    ]
    for key, state, kind in (
        ("address_checks", "exact", "address_index"),
        ("port_checks", "located", "nested_port_iteration"),
    ):
        for check in record.get(key, ()):
            if check["stage"] != "reply" or check["state"] != state:
                continue
            if key == "port_checks" and check.get("possible_sources") != ["nested_ports"]:
                continue
            _require(check["turn"] < check["visible_from"])
            found.append(
                {
                    "kind": kind,
                    "turn": check["turn"],
                    "issued": check["issued"],
                    "verified_from": check["visible_from"],
                    "verified_by": "reply",
                }
            )
    for check in record.get("container_checks", ()):
        _require(check["turn"] < check["visible_from"])
        found.append(
            {
                "kind": "container_index",
                "turn": check["turn"],
                "issued": check["issued"],
                "column": check["column"],
                **({"field": check["field"]} if "field" in check else {}),
                "verified_from": check["visible_from"],
                "verified_by": "reply",
            }
        )
    return _unique_verified(found)


def _completed_actions(history, turn):
    """Only after _inventory(..., complete=True). Do not invent the next choice."""
    end = next(i for i in range(len(history) - 1, -1, -1) if history[i]["role"] == "assistant")
    draft = pending(history[: end + 1], compacted=False)
    _require(draft and draft["turn"] == turn)
    # The draft may include receipts from the preceding batch. Replace
    # those observations with just the receipts available since this draft.
    latest = decision_endpoints.observations(history, latest_only=True)
    draft["address_checks"] = list(decision_endpoints.address_receipts(latest, turn + 1))
    draft["port_checks"] = list(decision_endpoints.receipts(latest, turn + 1))
    draft["container_checks"] = list(decision_columns.container_receipts(history))
    items = verified_actions(draft)
    _require(all(v["turn"] == turn and v["issued"] is not None for v in items))
    return items


def first_verified(report):
    """Earliest tied actions that can already be substantiated in this prefix."""
    return _first(verified_actions(report), "turn")


def _advance_verified(previous, step):
    # A later receipt can add a tie to the first batch. Replacing the entire
    # batch or freezing the first nonempty list would lose one of its members.
    return _first(_unique_verified([*previous, *verified_actions(step)]), "turn")


def earliest(report):
    """Read the latest available series, including records produced by older versions."""
    return report.get("first_action", report.get("first_with_time", report["first_issue"]))


def _column_losses(prefix, notices):
    """Preserve the original column positions only for an exact pending drop.

    Recheck the dispatch proposal on this prefix. Do not parse rendered advice,
    expose its private draft, or infer a drop from a repeated container index.
    """
    drops = {n["issued"]: n for n in notices if n["category"] == "table_columns"}
    if not drops:
        return
    for proposal in table_dispatch.plan(prefix):
        row = proposal.summary
        notice = drops.get(row["issued"])
        if (
            notice
            and not row.get("retry")
            and notice["reason"] == row["issue"]
            and notice["prior"] == [row["prior_issued"]]
        ):
            yield {
                "turn": row["turn"],
                "issued": row["issued"],
                "prior_issued": row["prior_issued"],
                "prior_visible_from": row["visible_from"],
                "issue": row["issue"],
                "columns": row["columns"],
                "text_filter": row["text_filter"],
            }


def _classify(prefix, note, *, compare_windows=False):
    """Only inspect a validated current decision. Never accept a caller's finding."""
    turn = note["turn"]
    pending = prefix[-1]
    events, gaps, syntax = [], [], []
    changes, endpoint_changes = {}, []
    calls = pending.get("tool_calls")
    has_query = any(c["function"]["name"] == endpoint_retry._TOOL for c in calls or ())
    prior = decision_endpoints.observations(prefix[:-1], latest_only=not has_query)
    port_checks = list(decision_endpoints.receipts(prior, turn))
    address_checks = list(decision_endpoints.address_receipts(prior, turn))
    if calls:
        _, issued = dispatch_review._inventory(prefix)
        sources = {
            item["issued"]: item["prior"]
            for item in note["notices"]
            if (item["category"], item["reason"]) == ("log_filter", "filter_conflict")
        }
        for call in calls:
            fn = call["function"]
            n = issued[call["id"]]
            if bad := _syntax(fn, turn, n):
                syntax.append(bad)
            elif fn["name"] == "fetch_pod_logs" and _impossible_log(fn):
                events.append(_location(turn, n, "empty_by_construction", sources.get(n, [])))
        if has_query:
            events.extend(_endpoint_checks(prefix, turn, issued, prior, port_checks, address_checks, changes))
    for item in note["notices"]:
        category, reason = item["category"], item["reason"]
        number, prior = item["issued"], item["prior"]
        if category == "table_columns" or (category == "endpoint" and reason == "field_omitted"):
            gaps.append(_location(turn, number, "check_fields", prior))
            if category == "endpoint" and number in changes and prior == [changes[number]["prior_issued"]]:
                endpoint_changes.append(changes[number])

    events.sort(key=lambda event: event["issued"])
    step = {"turn": turn, "events": events, "gaps": gaps, "syntax": syntax}
    if losses := list(_column_losses(prefix, note["notices"])):
        step["column_losses"] = losses
    if endpoint_changes:
        step["endpoint_changes"] = endpoint_changes
    if address_checks:
        step["address_checks"] = address_checks
    if port_checks:
        step["port_checks"] = port_checks
    drafts = [(issued[c["id"]], c) for c in calls] if calls else []
    if compare_windows is True and (checks := list(decision_windows.checks(turn, drafts))):
        # Hypothetical executors only. Not part of events, actions, or a tool authorization.
        disjoint, tails = decision_windows.partition(checks)
        step["window_comparison"] = {
            "upstream_sha": decision_windows.log_precision.SHA,
            "alternative": decision_windows.log_precision.MODE,
            "checks": disjoint,
            **({"tail_checks": tails} if tails else {}),
        }
    if columns := list(decision_columns.checks(prefix[:-1], turn, drafts)):
        step["column_checks"] = columns
    if containers := list(decision_columns.container_receipts(prefix[:-1])):
        step["container_checks"] = containers
    if metadata := list(decision_metadata.checks(turn, drafts)):
        step["metadata_checks"] = metadata
    if selectors := list(decision_selectors.checks(prefix[:-1], turn, drafts)):
        step["selector_checks"] = selectors
    if times := list(decision_log_time.checks(prefix[:-1], turn, drafts)):
        step["time_checks"] = times
    if updates := decision_filters.latest(prefix[:-1], turn):
        step["filter_updates"] = updates
    if pages := decision_status.collect(prefix[:-1]):
        step["status_pages"] = pages
    if note["state"] == "answer":
        if (check := note.get("symptom_check")) and not check.get("qualified"):
            src = check["source"]
            _require(src["visible_from"] <= turn)
            step["answer_evidence"] = decision_scope.evidence(prefix[:-1], check)
            events.append(
                _location(
                    turn,
                    None,
                    "scope_conflict",
                    [src["issued"]],
                    field=check["field"],
                    source_visible=src["visible_from"],
                )
            )
        message = {k: v for k, v in pending.items() if k != "token_count"}
        if check := decision_series.check(message, turn):
            facts = {k: check[k] for k in ("field", "basis", "count", "rank", "reported_ms", "median_ms")}
            events.append(_location(turn, None, "median_conflict", [], **facts))

        if terminal := decision_terminal.review(prefix[:-1], message, turn):
            step["terminal"] = terminal
        if checks := decision_log_scope.review(prefix[:-1], message):
            step["exclusion_log_checks"] = checks

    return step


def _prefix(messages, compacted):
    _require(compacted is False and type(messages) in (tuple, list) and messages)
    _require(holmes_io._same_json(list(messages), list(messages)))
    # One investigation. A second prompt or intermediate terminal decision
    # would make the previous conditions unsafe to reuse.
    started = False
    users = 0
    for i, msg in enumerate(messages):
        role = msg["role"]
        if role == "assistant":
            _require(decision_review._unsigned_message(msg) is not None)
            started = True
            _require(msg.get("tool_calls") or i == len(messages) - 1)
        elif role == "tool":
            _require(started and msg.get("content") != _OMITTED_LOG)
        else:
            _require(msg.get("content") != _BATCH_BOUNDARY)
            users += int(role == "user")
            _require(not started and users <= 1 and role in ("user", "system", "developer"))
    _require(messages[-1]["role"] == "assistant")


def pending(messages, *, compacted, compare_windows=False):
    """Use just the latest draft. None means the boundary could not be verified."""
    try:
        _prefix(messages, compacted)
        note = decision_review.review(messages)
        _require(note["state"] in ("tools", "answer"))
        return _classify(messages, note, compare_windows=compare_windows)
    except dispatch_review._INVALID:
        return None


def _first(rows, key):
    return [item for item in rows if item[key] == rows[0][key]] if rows else []


def locate(messages, *, compacted):
    """Replay through the last draft. Later corroboration cannot change a detection."""
    from triage import decision_recovery

    try:
        _prefix(messages, compacted)
        events, errors, gaps, syntax = [], [], [], []
        port_checks, address_checks, time_checks, column_checks = [], [], [], []
        first_action, selector_checks, metadata_checks = [], [], []
        column_losses, endpoint_changes, container_checks = [], [], []
        first_issue, first_with_time = [], []
        turns = {}
        preview = None
        turn = 0
        for index, msg in enumerate(messages):
            if msg["role"] != "assistant":
                continue
            turn += 1
            note = decision_review.review(messages[: index + 1])
            _require(note["state"] in ("tools", "answer") and note["turn"] == turn)
            step = _classify(messages[: index + 1], note)
            column_checks.extend(step.get("column_checks", ()))
            container_checks.extend(step.get("container_checks", ()))
            selector_checks.extend(step.get("selector_checks", ()))
            metadata_checks.extend(step.get("metadata_checks", ()))
            if not first_action:
                first_action = actions(step)
            port_checks.extend(step.get("port_checks", ()))
            address_checks.extend(step.get("address_checks", ()))
            time_checks.extend(step.get("time_checks", ()))
            events.extend(step["events"])
            syntax.extend(step["syntax"])
            if not first_issue:
                first_issue = issues(step)
            if not first_with_time:
                first_with_time = issues_with_time(step)
            gaps.extend(step["gaps"])
            column_losses.extend(step.get("column_losses", ()))
            endpoint_changes.extend(step.get("endpoint_changes", ()))
            for issue in note["reply_issues"]:
                # A literal filter suspicion does not establish a tool error.
                if issue["diagnostic"] != "literal_filter":
                    n = issue["issued"]
                    errors.append(
                        {
                            "issued": n,
                            "turn": turns[n],
                            "visible_from": turn,
                            "kind": issue["diagnostic"],
                        }
                    )
            candidate = note["candidate"] or {}
            if preview is None and candidate.get("state") == "candidate":
                preview = {
                    "turn": turn,
                    "issued": len(turns) + candidate["position"],
                    "kind": candidate["kind"],
                }
            for _ in msg.get("tool_calls") or ():
                turns[len(turns) + 1] = turn

        # A separate pass joins only the observed effects of *later* actions.
        # No future evidence feeds the choice or the coordinates above.
        coverage = decision_recovery.collect(messages)
        by_number = {e["issued"]: e for e in errors}
        for number, proof in sorted(coverage.items()):
            if number in by_number:
                origin = by_number[number]
                _require(origin["visible_from"] < proof["visible_from"] <= turn)
                _require(
                    all(origin["visible_from"] <= turns[n] < proof["visible_from"] for n in proof["issued"])
                )
                origin["followup"] = proof

        filters = decision_filters.collect(messages, events)
        status_pages = decision_status.collect(messages, latest_only=False)
        return {
            "version": 1,
            **({"filter_checks": filters} if filters else {}),
            **({"status_pages": status_pages} if status_pages else {}),
            **({"port_checks": port_checks} if port_checks else {}),
            **({"address_checks": address_checks} if address_checks else {}),
            **({"column_checks": column_checks} if column_checks else {}),
            **({"container_checks": container_checks} if container_checks else {}),
            **({"column_losses": column_losses} if column_losses else {}),
            **({"endpoint_changes": endpoint_changes} if endpoint_changes else {}),
            **({"selector_checks": selector_checks} if selector_checks else {}),
            **({"metadata_checks": metadata_checks} if metadata_checks else {}),
            **({"first_action": first_action} if column_checks or selector_checks or metadata_checks else {}),
            **({"time_checks": time_checks, "first_with_time": first_with_time} if time_checks else {}),
            "turns": turn,
            "calls": len(turns),
            "last": note["state"],
            **{k: step[k] for k in ("terminal", "answer_evidence", "exclusion_log_checks") if k in step},
            "first": _first(events, "turn"),
            "first_issue": first_issue,
            "syntax": syntax,
            "events": events,
            "first_error": _first(errors, "visible_from"),
            "errors": errors,
            "first_preview": preview,
            "gaps": gaps,
        }
    except dispatch_review._INVALID:
        return None
