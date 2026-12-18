"""Hypothetical executor behavior from a public draft, independent of replies."""

from __future__ import annotations

from triage import (
    decision_log_time,
    dispatch_review,
    log_pages,
    log_precision,
    log_preview,
    log_retry,
    log_window_preflight,
    query_review,
    tool_evidence,
    tool_retry_context,
    turn_replay,
)


def parameters(request):
    fn = request["function"]
    if fn["name"] == "fetch_pod_logs" and tool_retry_context._plain(request, {}):
        value = query_review._object(fn["arguments"])
        if value:
            return decision_log_time._expanded(value)
    return None


def compare(params):
    a = log_window_preflight.predict(params, mode=log_window_preflight.UPSTREAM)
    b = log_window_preflight.predict(params, mode=log_precision.MODE)
    if a and b and not b.disjoint and b.effective == a.requested:
        return a
    return None


def checks(turn, drafts):
    """This is an executor comparison. Do not add these to action errors."""
    for number, request in drafts:
        window = compare(parameters(request))
        if window is None:
            continue
        row = {"turn": turn, "issued": number, **window.offsets()}
        if window.disjoint:
            yield row
        elif window.effective[1] < window.requested[1]:
            yield {**row, "tail_ms": window.requested[1] - window.effective[1]}


def partition(rows):
    """Preserve the existing disjoint-only list, even on a mixed parallel turn."""
    disjoint, tails = [], []
    for row in rows:
        (tails if "tail_ms" in row else disjoint).append(row)
    return disjoint, tails


def _receipt(o, params, message):
    # Positive statements require a closed, validated page. An error message,
    # a stale footer or a missing echo can never be described as an empty page.
    if o["kind"] == "empty" and tool_evidence.status_ok(message, "no_data"):
        return {
            "visible_from": o["visible_from"],
            "stage": o["stage"],
            "after_text": o["matched"] - o["excluded"],
            "shown": 0,
        }
    if o["kind"] != "other":
        return None
    state, body = turn_replay.visible_body(params, message, log_retry.TOOL)
    if state != "verified" or not log_pages._time_bounds(
        params, log_preview.split_output(body)[1], require_closed=True
    ):
        return None
    if (totals := log_retry.reply(params, message, body)) and totals.get("shown"):
        return {"visible_from": o["visible_from"], "shown": totals["shown"], "available": totals["available"]}
    return None


def timeline(messages):
    """Given a checked, complete prefix, attach only receipts available at its last draft."""
    _, indices = dispatch_review._inventory(messages)
    sent = {}
    turn = 0
    result = {}
    for message in messages:
        if message["role"] != "assistant":
            continue
        turn += 1
        drafts = [(indices[r["id"]], r) for r in message.get("tool_calls") or ()]
        for n, req in drafts:
            if (params := parameters(req)) is not None:
                sent[n] = params
        for event in checks(turn, drafts):
            result[event["issued"]] = event
    if not result:
        return []
    history = log_retry.scan(messages, indices)
    replies = {indices[m["tool_call_id"]]: m for m in messages if m["role"] == "tool"}
    observations = {o["call"]: o for o in history["observations"]}
    targets = {n: [event] for n, event in result.items()}
    for step in history["decisions"]:
        if step["state"] != "compare":
            continue
        n, old = step["call"], step["prior"][0]
        if (
            old in result
            and tool_evidence.status_ok(replies[old], "no_data")
            and log_window_preflight.expansion(sent.get(old), sent.get(n), mode=log_window_preflight.UPSTREAM)
            == "expanded"
        ):
            follow = {"turn": step["turn"], "issued": n}
            result[old].setdefault("expansions", []).append(follow)
            # A wider retry can still end early and receive its own warning.
            targets.setdefault(n, []).append(follow)
    for n, items in targets.items():
        if n in observations and (receipt := _receipt(observations[n], sent[n], replies[n])):
            for item in items:
                item["page"] = receipt.copy()
    return list(result.values())


def through(rows, turn):
    """Independently project a complete audit for the CLI's prefix check."""

    def visible(item):
        return {
            k: v for k, v in item.items() if k != "expansions" and (k != "page" or v["visible_from"] <= turn)
        }

    out = []
    for event in rows:
        if event["turn"] > turn:
            continue
        item = visible(event)
        later = [visible(v) for v in event.get("expansions", ()) if v["turn"] <= turn]
        if later:
            item["expansions"] = later
        out.append(item)
    return out


def _reply_text(item):
    page = item.get("page")
    if not page:
        return ""
    note = f"第 {page['visible_from']} 轮看到"
    if page["shown"]:
        if page["available"] == page["shown"]:
            return note + f" {page['shown']} 行。"
        return note + f" {page['available']} 行中展示了 {page['shown']} 行。"
    if page["stage"] == "time":
        return note + f"文本筛选还剩 {page['after_text']} 行，时间筛选后为 0 行。"
    return note + "空页，时间筛选之前就没有剩余行。"


def describe(check):
    a, b = check["requested_ms"]
    prefix = f"第 {check['turn']} 轮 #{check['issued']}"
    if "tail_ms" in check:
        note = prefix + f" 整秒版与请求有交集，但筛选范围少了末尾 {check['tail_ms']} 毫秒。"
        if lead := a - check["effective_ms"][0]:
            note += f"起点提前了 {lead} 毫秒。"
    else:
        note = prefix + f" 请求该秒第 {a} 至 {b} 毫秒，整秒版只检查第 0 毫秒。"
    note += _reply_text(check)
    for follow in check.get("expansions", ()):
        note += f"第 {follow['turn']} 轮 #{follow['issued']} 仅扩时间范围。" + _reply_text(follow)
    return note
