"""Detached old-log view for an invited tool review. Never use it as a source transcript."""

from __future__ import annotations

import json
from copy import deepcopy
from hashlib import sha256
from weakref import ref

from triage import (
    decision_drift,
    dispatch_review,
    drift_prompt,
    drift_self_review,
    holmes_io,
    log_funnel,
    log_stages,
    log_time,
    query_review,
    tool_evidence,
    tool_retry_context,
    turn_replay,
)
from triage.dispatch_review import _require

_LOG = "fetch_pod_logs"
_PLACEHOLDER = decision_drift._OMITTED_LOG
_SCOPE = "本次只核对工具请求。旧日志有省略，无法从省略标记判断日志内容、业务结果或是否恢复。"


def _eligible(request, reply):
    fn = request["function"]
    if (
        fn["name"] != _LOG
        or reply.get("name") != _LOG
        or request["id"] != reply.get("tool_call_id")
        or not tool_retry_context._plain(request, reply)
        or not tool_evidence.status_ok(reply, "success")
    ):
        return False
    sent = query_review._object(fn["arguments"])
    if not sent:
        return False
    state, body = turn_replay.visible_body(sent, reply, _LOG)
    if state != "verified":
        return False
    params = {"exclude_filter": None, **sent}
    if not tool_evidence.parameters_match(_LOG, sent, params) or not log_stages._request_service(params):
        return False
    if not log_stages._scope(params) and not (
        params["end_time"] is None and log_time.timestamp_ns(params["start_time"]) is not None
    ):
        return False
    totals = log_funnel._formatted_totals(params, body)
    return bool(totals and totals["shown"] > 0)


def candidates(rows, issued):
    """Only after _checked_history. Select without knowing whether any issue was found."""
    last = max(i for i, m in enumerate(rows) if m["role"] == "assistant")
    requests = {r["id"]: r for m in rows[:last] if m["role"] == "assistant" for r in m["tool_calls"]}
    selected = {}
    for i, m in enumerate(rows[:last]):
        if m["role"] != "tool" or m["name"] != _LOG or m.get("token_count", 0) <= 256:
            continue
        key = m["tool_call_id"]
        if _eligible(requests[key], m):
            selected[issued[key]] = i
    return selected


def _digest(messages):
    # Unlike the live stream cache check, bind the exact metadata presented to
    # the host too. Reject stale token counts restored to a replacement.
    _require(type(messages) is list and holmes_io._same_json(messages, messages))
    payload = json.dumps(messages, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(payload.encode("utf-8")).digest()


def _view(rows, slots):
    """For checked old pages only. Measurement and the host must render the same messages."""
    question = drift_self_review.first_question()
    question["content"] = _SCOPE + "\n" + question["content"]
    messages = deepcopy(rows)
    for index in slots.values():
        messages[index]["content"] = _PLACEHOLDER
        del messages[index]["token_count"]
    messages.append(question)
    return messages


def _prepare(actor, rows, prior, request_id):
    _require(type(request_id) is str and request_id.strip())
    through, issued = drift_prompt._checked_history(rows)
    slots = candidates(rows, issued)
    if not slots:
        return None
    # Freeze only the public scoring coordinates from the original prefix.
    session = drift_self_review._freeze_first(rows, prior, request_id, through, issued, omitted=slots)
    messages = _view(rows, slots)
    count = len(slots)

    def score(body, *, request_id):
        report = session["finish"](body, request_id=request_id)
        if report is None:
            return None
        return {**report, "input": "older_logs_omitted", "omitted_logs": count}

    bind = _binding(actor, through, request_id, messages, score)
    return {"through_turn": through, "omitted_logs": count, "messages": messages, "bind": bind}


def _binding(actor, through, request_id, messages, callback):
    """Bind a detached input once, then take only its first answer, even after the host advances."""
    pending = [(request_id, _digest(messages), callback)]
    owner = ref(actor)

    def bind(history, *, compacted, sent, request_id):
        try:
            expected_id, expected_digest, score = pending.pop()
            _require(type(request_id) is str and request_id == expected_id)
            observer = owner()
            _require(observer is not None and observer.active and observer.observed == through)
            _require(compacted is False and _digest(sent) == expected_digest)
            # Continuity digests alone serialize a tuple like a list. Recheck
            # the original JSON types as well as the detached copy at binding.
            _require(type(history) is list and holmes_io._same_json(history, history))
            # Check the same observer and original receipts again at send time.
            # A later choice must never retarget this view.
            ready = observer._completed(history, compacted, lambda _: {"through_turn": through})
            _require(ready is not None)
        except dispatch_review._INVALID:
            return None

        remaining = [score]

        def finish(body, *, request_id):
            try:
                consume = remaining.pop()
            except IndexError:
                return None
            if type(request_id) is not str or request_id != expected_id:
                return None
            return consume(body, request_id=request_id)

        return finish

    return bind
