"""Compare issue-time checks with verified after-reply hints on the original FL cohort."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256

from scripts import log_retry_review, review_queue, review_queue_audit, trajectory_cost
from triage import (
    coach_feedback,
    dispatch_review,
    holmes_io,
    log_envelope,
    log_retry,
    log_target,
    query_arguments,
    query_outcome,
    query_review,
    tool_evidence,
    turn_replay,
)


def _require(ok):
    if not ok:
        raise ValueError("cannot reconcile review events")


def _freeze(messages, *, static_checks=False):
    """No archive or grades. Capture IDs separately for local alignment only."""
    order, notices = [], {}
    for i, msg in enumerate(messages):
        if msg["role"] != "assistant":
            continue
        decision = dispatch_review.plan(messages[: i + 1], static_checks=static_checks)
        _require(decision.state in {"ready", "empty"})
        for position, req in enumerate(msg.get("tool_calls") or (), 1):
            order.append((req["id"], decision.turn, position))
        for item in decision.items:
            row = item.summary
            n = row["issued"]
            _require(n not in notices and order[n - 1][1:] == (decision.turn, row["position"]))
            notices[n] = row
    return order, notices


def _check_originals(raw, messages, indices, order, numbers):
    """The queue already verifies after-reply hints. Bind the remaining issue-only rows as well."""
    if not numbers:
        return
    requests, replies = holmes_io.completed_tools(messages)
    for number in numbers:
        cid = order[number - 1][0]
        request, reply = requests[cid], replies[cid]
        n = indices[cid]
        call = raw["tool_calls"][n - 1]
        _require(query_arguments._single_receipt(call))
        name = request["function"]["name"]
        if name in query_review.TOOLS:
            _require(coach_feedback.bound(request, reply, call))
            continue
        saved = call["result"]
        _require(
            name == log_retry.TOOL
            and all(
                e.get("name", name) == e.get("tool_name", name) == name
                and e.get("tool_call_id", cid) == cid
                and e.get("role", "tool") == "tool"
                and e.get("images") in (None, [])
                for e in (call, saved, reply)
            )
        )
        _require(call.get("data") in (None, ""))
        if log_envelope.invalid_json(request["function"]["arguments"]):
            _require(query_arguments.receipt_consistent(call, request, reply))
            _require(coach_feedback.bound(request, reply, call))
            continue
        params = holmes_io.parse_object(request["function"]["arguments"])
        if "arguments" in params and log_envelope.bound_copy(call, request, reply):
            continue
        _require(tool_evidence.parameters_match(name, params, saved.get("params")))
        if saved.get("status") == "error":
            if log_target.not_found(call, request, reply):
                continue
            if any(params.get(key) == "null" for key in dispatch_review._TIME_FIELDS):
                # Verify the archived failure separately from the issue-time warning.
                error = "Error fetching logs: Unknown string format: null"
                issue, body = tool_evidence.unpack(reply.get("content"), params, cid, name, require_echo=True)
                _require(
                    query_arguments.receipt_consistent(call, request, reply)
                    and not issue and body == error + ":\n\n"
                    and saved.get("error") == error and saved.get("data") in (None, "")
                    and all(tool_evidence.agrees_with_error(item, error) for item in (call, saved, reply))
                )
                continue
            decisions = log_retry.scan(messages, indices)["decisions"]
            (step,) = [d for d in decisions if d["call"] == n and d["state"] == "compare"]
            _require(log_retry_review._refused(raw, {n: params}, step, reply))
        else:
            _require(saved.get("status") in ("success", "no_data"))
            _require(not tool_evidence.result_problem(call, params, message=reply))
            state, body = turn_replay.visible_body(params, reply, name)
            _require(state == "verified" and isinstance(saved.get("data"), str))
            _require(body == saved["data"].replace("\r\n", "\n"))


def _check_target_sources(raw, messages, indices, order, notices):
    """Bind the evidence behind a name warning after freezing every issue-time decision."""
    targets = {n: row for n, row in notices.items() if row["category"] == "log_target"}
    if not targets:
        return
    requests, replies = holmes_io.completed_tools(messages)
    for number, row in targets.items():
        turn = order[number - 1][1]
        expected = {"pod_delete_event": "events", "pod_name_gap": "pods"}[row["reason"]]
        verified = 0
        for prior in row["prior"]:
            _require(type(prior) is int and 0 < prior < number)
            cid, sent, _ = order[prior - 1]
            req, reply = requests[cid], replies[cid]
            call = raw["tool_calls"][indices[cid] - 1]
            _require(sent < turn and query_arguments.receipt_consistent(call, req, reply))
            fn = req["function"]
            if fn["name"] == log_retry.TOOL:
                # A combined empty-page warning can cite earlier log calls as well.
                _check_originals(raw, messages, indices, order, [prior])
                continue
            _require(fn["name"] == "kubernetes_jq_query" and coach_feedback.bound(req, reply, call))
            _require(holmes_io.parse_object(fn["arguments"])["kind"].lower() == expected)
            verified += 1
        _require(verified > 0)


def _check_repeats(raw, messages, indices, order, notices):
    """A duplicate in the prefix is not proof that the repeat guard actually ran."""
    selected = {
        n: row for n, row in notices.items()
        if (row["category"], row["reason"]) in (("log_repeat", "same_parameters"), ("log_retry", "unchanged"))
    }
    refused = set()
    if not selected:
        return refused
    requests, replies = holmes_io.completed_tools(messages)
    for n, row in selected.items():
        (prior,) = row["prior"]
        _require(type(prior) is int and 0 < prior < n and order[prior - 1][1] < order[n - 1][1])
        old, new = order[prior - 1][0], order[n - 1][0]
        params = holmes_io.parse_object(requests[new]["function"]["arguments"])
        for cid in (old, new):
            call = raw["tool_calls"][indices[cid] - 1]
            request, reply = requests[cid], replies[cid]
            _require(query_arguments.receipt_consistent(call, request, reply))
            _require(request["function"]["name"] == log_retry.TOOL)
            _require(holmes_io._same_json(holmes_io.parse_object(request["function"]["arguments"]), params))
            _require(holmes_io._same_json(call["result"].get("params"), params))
        _require(raw["tool_calls"][indices[old] - 1]["result"]["status"] in ("success", "no_data"))
        _check_originals(raw, messages, indices, order, [prior])
        if raw["tool_calls"][indices[new] - 1]["result"]["status"] == "error":
            _require(log_retry_review.refusal_matches(raw, params, indices[new], indices[old], replies[new]))
            refused.add(n)
    return refused


def _outcomes(raw, messages, indices, order, notices):
    selected = {n: row for n, row in notices.items() if row["category"] == "query_static"}
    if not selected:
        return {}
    requests, replies = holmes_io.completed_tools(messages)
    results = {}
    for n, row in selected.items():
        cid, turn, _ = order[n - 1]
        _require(row["action"] == "verify" and not row["prior"])
        outcome = query_outcome.assess(
            requests[cid],
            replies[cid],
            raw["tool_calls"][indices[cid] - 1],
            issued=n,
            turn=turn,
            reason=row["reason"],
        )
        results[n] = {"static_reason": row["reason"], "static_outcome": outcome}
    return results


def audit(raw, *, static_checks=False):
    """One row per affected request, regardless of the number of opportunities to intervene."""
    messages = holmes_io.history(raw)
    order, before = _freeze(messages, static_checks=static_checks)
    usage, ledger = trajectory_cost.audit(raw)
    indices = {call["tool_call_id"]: n for n, call in enumerate(raw["tool_calls"], 1)}
    actual = {row["call"]: row for row in ledger}
    _require(len(order) == len(indices) == len(ledger) == len(actual))
    review = review_queue.freeze(raw)
    _require(review["tools"] in ("verified", "tool_only"))
    after = {}
    for hint in review["hints"]:
        n = hint["issued"]
        _require(hint["confirmed"] is True and n not in after and 1 <= n <= len(order))
        token, turn, _ = order[n - 1]
        _require(hint["call"] == indices[token] and hint["turn"] == turn and hint["visible_from"] == turn + 1)
        after[n] = hint
    _check_target_sources(raw, messages, indices, order, before)
    verified = _check_repeats(raw, messages, indices, order, before)
    _check_originals(raw, messages, indices, order, before.keys() - after.keys() - verified)
    assessment = _outcomes(raw, messages, indices, order, before)
    rows = []
    for n in sorted(before.keys() | after.keys()):
        cid, turn, position = order[n - 1]
        recorded = actual[indices[cid]]
        _require(recorded["turn"] == turn)
        early, late = before.get(n, {}), after.get(n, {})
        rows.append(
            {
                "issued": n,
                "turn": turn,
                "position": position,
                "before": early.get("category"),
                "preview": early.get("action") == "preview",
                "after": late.get("code"),
                "visible_from": late.get("visible_from"),
                **assessment.get(n, {}),
                **{key: recorded[key] for key in ("call", "status", "tokens_once", "exposure")},
            }
        )
    return {
        "requests": len(order),
        "total_tokens": usage["total_tokens"],
        "tools": review["tools"],
        "rows": rows,
    }


def _calls(rows):
    return {
        "requests": len(rows),
        "previews": sum(row["preview"] for row in rows),
        "outer_status": dict(sorted(Counter(row["status"] for row in rows).items())),
        "tokens_once": sum(row["tokens_once"] for row in rows),
        "exposure": sum(row["exposure"] for row in rows),
    }


def summarize(runs, labels):
    """Do not assign a grade to a request. Separate same-run and same-request overlap."""
    _require(runs and runs.keys() == labels.keys())
    rows = []
    before, after, preview, same = set(), set(), set(), set()
    for name, run in runs.items():
        _require(type(labels[name]["passed"]) is bool)
        affected = run["rows"]
        _require(len({r["issued"] for r in affected}) == len({r["call"] for r in affected}) == len(affected))
        for row in affected:
            _require(row["before"] or row["after"])
            if row["before"]:
                before.add(name)
            if row["after"]:
                after.add(name)
            if row["preview"]:
                preview.add(name)
            if row["before"] and row["after"]:
                same.add(name)
            rows.append(row)

    def coverage(names):
        passed = sum(labels[k]["passed"] for k in names)
        return {"runs": len(names), "passed": passed, "failed": len(names) - passed}

    groups = {
        "all": set(runs),
        "before": before,
        "after": after,
        "previews": preview,
        "both_in_run": before & after,
        "both_on_request": same,
        "either": before | after,
        "neither": set(runs) - before - after,
    }
    return {
        "requests": sum(r["requests"] for r in runs.values()),
        "tools_only": sum(r["tools"] == "tool_only" for r in runs.values()),
        "calls": {
            "before_only": _calls([r for r in rows if not r["after"]]),
            "after_only": _calls([r for r in rows if not r["before"]]),
            "both": _calls([r for r in rows if r["before"] and r["after"]]),
            "either": _calls(rows),
        },
        "coverage": {key: coverage(names) for key, names in groups.items()},
    }


def _summarize_static(runs):
    by_reason = {}
    outcomes = Counter()
    for report in runs.values():
        for row in report["rows"]:
            if row["before"] == "query_static":
                reason, result = row["static_reason"], row["static_outcome"]
                by_reason.setdefault(reason, Counter())[result] += 1
                outcomes[result] += 1
    return {
        "requests": sum(outcomes.values()),
        "outcomes": dict(sorted(outcomes.items())),
        "by_reason": {k: dict(sorted(v.items())) for k, v in sorted(by_reason.items())},
    }


def collect(*, static_checks=False):
    expected = trajectory_cost.FILES
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(expected and tuple(p.name for p in files) == expected and len(set(expected)) == len(files))
    runs, digests = {}, {}
    for path in files:
        payload = holmes_io.read_payload(path)
        raw = holmes_io.parse_object(payload)
        runs[path.name] = audit(raw, static_checks=True) if static_checks else audit(raw)
        digests[path.name] = sha256(payload).hexdigest()
    # Only now open the grade table, blind key and batch index. Bind them to the bytes just used.
    labels, checks = review_queue_audit.checked_grades(runs, digests, verify_snapshot=True)
    report = {"version": 1, **checks, **summarize(runs, labels), "runs": runs}
    if static_checks:
        report.update(version=2, static_checks=True, static=_summarize_static(runs))
    return report


def render(data):
    coverage = data["coverage"]
    rows = [
        f"在 {coverage['all']['runs']} 份原学习记录的 {data['requests']} 个请求上，按同一次调用核对。",
        "",
        "检查时点        请求数    外层成功    首次记录 token    累计携带 token",
    ]
    for key, label in (
        ("before_only", "仅发出前"),
        ("both", "两个时点"),
        ("after_only", "仅回包后"),
        ("either", "合并去重"),
    ):
        c = data["calls"][key]
        rows.append(
            f"{label} {c['requests']:>12} {c['outer_status'].get('success', 0):>11}"
            f" {c['tokens_once']:>17,} {c['exposure']:>17,}"
        )
    if data.get("static_checks"):
        static = data["static"]
        counts = static["outcomes"]
        rows.append("")
        rows.append(f"其中有 {static['requests']} 条独立的查询写法提醒。以下只核对这些请求的具体诊断。")
        for key, text in (
            ("exact", "报错明确指向所提示的写法"),
            ("category_only", "仅错误大类相同"),
            ("untested_address", "地址查询结果为空，无法验证"),
            ("no_diagnostic", "回包没有报错"),
            ("different_error", "其他类别的报错"),
            ("unverified", "无法核实诊断"),
        ):
            rows.append(f"{text}有 {counts.get(key, 0)} 条。")
    rows.extend(["", "同一份调查可能有多次提醒。以下按调查核对原盲评。"])
    for key, label in (
        ("before", "发出前有提示"),
        ("after", "回包后有提示"),
        ("either", "至少一处有提示"),
        ("neither", "均无提示"),
    ):
        group = coverage[key]
        rows.append(
            f"{label}共 {group['runs']} 份，原判通过 {group['passed']} 份，未通过 {group['failed']} 份。"
        )
    rows.append(
        f"有 {coverage['both_in_run']['runs']} 份在两个时点都有提示，"
        f"其中 {coverage['both_on_request']['runs']} 份至少有一次指向同一请求。"
    )
    rows.append("只核对原始记录，没有改动请求、调用模型或重新评分。历史上下文用量不能直接折算成节省的费用。")
    return "\n".join(rows)
