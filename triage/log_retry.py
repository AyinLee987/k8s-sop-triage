"""Compare a planned log query with the last independently visible page for that Pod.

No archive, tool execution, final diagnosis or saved judgement. The scanner can
stop immediately after an assistant message, before any response in its batch.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from triage import log_retry_bounds, log_stages, query_review, turn_replay
from triage.log_pages import _time_bounds
from triage.log_preview import split_output

TOOL = "fetch_pod_logs"
_FIELDS = ("filter", "exclude_filter", "start_time", "end_time", "limit")
COUNTERS = ("total", "matched", "excluded")
REPEAT_TEXT = (
    "Refusing to run this tool call because it has already been called during this session "
    "with the exact same parameters.\n"
    "Move on with your investigation to a different tool or change the parameter values."
)


@dataclass(repr=False)
class _Request:
    call: int
    turn: int
    params: dict | None
    reply: dict | None = field(default=None)

    @property
    def target(self):
        if not self.params:
            return None
        name, pod = self.params.get("namespace"), self.params.get("pod_name")
        if isinstance(name, str) and name.strip() and isinstance(pod, str) and pod.strip():
            return name, pod
        return None


def _read(request, message, visible_from):
    observation = {"call": request.call, "visible_from": visible_from, "kind": "unchecked"}
    if not log_stages._scope(request.params):
        return observation
    status, body = turn_replay.visible_body(request.params, message, TOOL)
    if status != "verified" or message.get("name") != TOOL:
        return observation
    if body == REPEAT_TEXT + ":\n\n":
        # A successful response can render the exact same message. Do not
        # label a refusal without separate post-run evidence.
        return {**observation, "kind": "repeat_text"}
    page = log_stages.parse_page(request.params, body)
    if not page:
        # This covers nonempty pages, tool messages and malformed footers.
        # Never infer success merely from a matching envelope.
        return {**observation, "kind": "other"}
    if request.params["end_time"] and not _time_bounds(
        request.params, split_output(body)[1], require_closed=True
    ):
        return {**observation, "kind": "unclosed"}
    return {
        **observation,
        "kind": "empty",
        **{k: page[k] for k in (*COUNTERS, "stage", "multiple_containers")},
    }


def _reason(previous, current, page, result):
    if result["bounds"][1]:
        return "possible"
    if current["filter"] and current["filter"] == current["exclude_filter"]:
        return "contradiction"
    if current == previous:
        return "unchanged"
    if page["stage"] == "source":
        return "source"
    if current["filter"] == previous["filter"]:
        if page["stage"] == "include":
            return "same_include"
        if page["stage"] == "exclude" and current["exclude_filter"] == previous["exclude_filter"]:
            return "same_exclude"
        if (
            page["stage"] == "time"
            and result["clock"] in ("same", "contained")
            and (page["excluded"] == 0 or current["exclude_filter"] == previous["exclude_filter"])
        ):
            return "time_subset"
    return "other_zero"


def _decision(request, earlier, unknown):
    base = {"call": request.call, "turn": request.turn}
    if not log_stages._scope(request.params):
        return {**base, "state": "unsupported"}
    if unknown and (not earlier or unknown >= earlier[-1].turn):
        return {**base, "state": "unknown_target"}
    if not earlier:
        return {**base, "state": "first"}
    last = earlier[-1].turn
    prior = [r for r in earlier if r.turn == last]
    if any(not r.reply for r in earlier):
        return {**base, "state": "pending"}
    if any(r.turn < last < r.reply["visible_from"] for r in earlier):
        return {**base, "state": "overlap"}
    if not any(r.reply["kind"] == "empty" for r in prior):
        return {**base, "state": "no_empty"}
    if len(prior) != 1:
        # There is no unique previous snapshot, even when the counts agree.
        return {**base, "state": "parallel", "prior": sorted(r.call for r in prior)}
    before = prior[0]
    page = before.reply
    previous, current = before.params, request.params
    try:
        result = log_retry_bounds.assess(previous, current, **{k: page[k] for k in COUNTERS})
    except ValueError:
        return {**base, "state": "inconsistent"}
    return {
        **base,
        "state": "compare",
        "prior": [before.call],
        "visible_from": page["visible_from"],
        "stage": page["stage"],
        "multiple_containers": page["multiple_containers"],
        "changes": [key for key in _FIELDS if previous[key] != current[key]],
        "reason": _reason(previous, current, page, result),
        **result,
    }


def _require(condition):
    if not condition:
        raise ValueError("ambiguous log request history")


def scan(messages, indices):
    """Return public issue-time comparisons and independently dated empty replies."""
    _require(isinstance(messages, list) and isinstance(indices, dict))
    turn = unknown = 0
    pending, seen, history = {}, set(), defaultdict(list)
    decisions, observations = [], []
    for message in messages:
        _require(isinstance(message, dict))
        role = message.get("role")
        if role == "assistant":
            turn += 1
            batch = message.get("tool_calls")
            if batch is None:
                continue
            _require(isinstance(batch, list))
            issued = []
            for req in batch:
                _require(isinstance(req, dict))
                cid = req.get("id")
                _require(isinstance(cid, str) and cid.strip() and cid not in pending)
                call = indices.get(cid)
                _require(type(call) is int and call >= 1 and call not in seen)
                seen.add(call)
                fn = req.get("function")
                _require(isinstance(fn, dict) and isinstance(fn.get("name"), str) and fn["name"].strip())
                pending[cid] = None
                if fn["name"] == TOOL:
                    action = _Request(call, turn, query_review._object(fn.get("arguments")))
                    decisions.append(_decision(action, history[action.target], unknown))
                    issued.append(action)
                    pending[cid] = action
            # Parallel requests all see the same pre-batch evidence.
            for action in issued:
                if action.target is None:
                    unknown = turn
                else:
                    history[action.target].append(action)
        elif role == "tool":
            cid = message.get("tool_call_id")
            _require(isinstance(cid, str) and cid in pending)
            if action := pending.pop(cid):
                action.reply = _read(action, message, turn + 1)
                observations.append(action.reply)
        else:
            _require(role in ("user", "system", "developer") and not message.get("tool_calls"))
    return {"decisions": decisions, "observations": observations}


def plans(messages, indices):
    """Export only the comparison at the current request. Do not tag earlier evidence."""
    rows = scan(messages, indices)["decisions"]
    keys = ("stage", "multiple_containers", "changes", "reason", "bounds", "clock", "opaque")
    return {
        step["call"]: {"prior": step["prior"][0], **{k: step[k] for k in keys}}
        for step in rows
        if step["state"] == "compare"
    }


def reply(params, message, body):
    """Visible response only. Text matching a refusal is not proof of its origin."""
    from triage.log_funnel import visible_totals

    if message.get("name") != TOOL or message.get("status", "success") != "success":
        return None
    if body == REPEAT_TEXT + ":\n\n":
        return {"repeat_text": True}
    return visible_totals(params, body)
