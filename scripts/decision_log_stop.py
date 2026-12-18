"""Closed-window decision after an optional log edit. Simulated fixed input, visible choices only."""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from functools import partial
from itertools import product
from unittest.mock import patch

from scripts import decision_log_first as first
from scripts import decision_log_report as report
from scripts import log_stages_repro as pages
from scripts import log_status_repro as status
from triage import (
    cart_request_review,
    coach_feedback,
    holmes_io,
    log_preview,
    turn_replay,
)

lab = first.loop
case = lab.case
_require = lab._require
_POLICIES = ("after_error", "fixed", "nonempty", "witness", "focused_only")
# (status code, duration, request number). No changing inputs between reads.
_OK = (200, 13, 1)
_SLOW = (200, 500, 2)
_OTHER = (503, 13, 3)
_FAIL = (500, 13, 4)
_COLLISION = (200, 500, 4)
_CASES = {
    "empty": (),
    "healthy": (_OK,),
    "unavailable": (_OTHER,),
    "duration": (_SLOW,),
    "nested": ((503, 500, 7),),
    "one": (_FAIL,),
    "last": (_OK, _OTHER, _FAIL),
    "penultimate": (_OK, _FAIL, _OTHER),
    "older": (_FAIL, _OK, _OTHER),
    "other_5xx": (_FAIL, _OTHER, _OK),
    "crowded": (_FAIL, _SLOW, (200, 500, 5)),
    "visible_conflict": (_COLLISION, _FAIL),
    "focused_compatible": (_SLOW, _OK, _FAIL),
    "focused_conflict": (_COLLISION, _OK, _FAIL),
    "broad_conflict": (_FAIL, (200, 13, 4)),
    "hidden_conflict": ((200, 13, 4), _OK, _FAIL),
}


def _source(rows):
    lines = []
    raw = []
    for i, (code, duration, key) in enumerate(rows, 1):
        ms = 135 * i
        row = status._done(ms, "completion", code, request=f"sample-{key}", took=duration, nested=key == 7)
        lines.append(f"[{pages.POD}/server] {pages.pinned._at(ms)} {row.text}")
        raw.append(row.text)
    return raw, "\n".join(lines)


def _wire(api, rows):
    params = report._page(api, 200)[0]
    raw, lines = _source(rows)
    wire = {
        name: pages.render_wire(api, {**params, "filter": value, "limit": 2}, lines, clock=pages._Clock)
        for name, value in (("early", "request complete"), ("late", "500"), ("peer", "irrelevant"))
    }
    for args, state, body in wire.values():
        expected = [text for text in raw if args["filter"] in text][-2:]
        visible = log_preview.split_output(body)[0].strip().splitlines()
        _require(visible == expected and state == ("success" if expected else "no_data"))
    return wire


def _request(label, params):
    return {"role": "assistant", "tool_calls": [case.mixed._call(label, lab.loop._LOG, params)]}


def _answer(messages):
    # Only GET /cart appears in these fixtures. A different request ID can never fill a gap.
    view = cart_request_review.review(messages)
    _require(view is not None)
    for row in view["requests"]:
        if row["http"] == 500:
            ref = row["references"][0]
            return json.dumps({k: ref[k] for k in ("issued", "completion_line")})
    return json.dumps({})


class _Choice:
    """Only the selected comparison, already-authorized query and current receipt are visible."""

    def __init__(self, policy, follow):
        self.policy = policy
        self.follow = follow
        self.calls = 0
        self.note = None

    def observe(self, guard, messages):
        note = guard.completed_log_evidence(messages, compacted=False)
        if guard.observed == 1:
            self.note = note
        else:
            _require(note is None)

    def decide(self, messages):
        self.calls += 1
        _require(self.calls == 1 and sum(m["role"] == "assistant" for m in messages) == 1)
        if self.policy == "focused_only":
            return None
        if self.policy == "witness":
            hit = (self.note or {}).get("witnesses", {}).get("http_500")
            if hit:
                # A general frontend witness and the /cart reference must
                # identify the very same visible completion.
                expected = {k: hit[k] for k in ("issued", "completion_line")}
                if holmes_io.parse_object(_answer(messages)) == expected:
                    return None
        if self.policy == "nonempty" and (self.note or {}).get("receipt", {}).get("state") == "nonempty":
            return None
        return deepcopy(self.follow)


def _run(ctx, wire, policy, *, position=None, reverse=False):
    adopt = policy in {"fixed", "nonempty", "witness"}
    api = case.mixed.coach_dispatch._dispatcher(ctx.source)
    initial = lab._requests(wire["early"][0], False, False, position=position)[0]
    expected = lab._requests(wire["early"][0], False, adopt, position=position)[0]
    follow = _request("late", wire["late"][0])
    if policy == "focused_only":
        initial = deepcopy(initial)
        initial["tool_calls"][(position or 1) - 1] = deepcopy(follow["tool_calls"][0])
        expected = deepcopy(initial)
    choice = _Choice(policy, follow)
    result, _ = _dispatch(ctx, api, wire, policy, initial, expected, choice, adopt, position, reverse)
    return result


def _dispatch(ctx, api, wire, policy, initial, expected, choice, adopt, position, reverse, *, lookup=None):
    reads = []

    def backend(*args):
        raise ValueError("unexpected tool")

    def fetch(params):
        if lookup is not None and reads:
            _require(reads == ["early"] and "late" not in wire)
            wire["late"] = lookup(params.model_dump())
        (label,) = [k for k, (p, _, _) in wire.items() if holmes_io._same_json(params.model_dump(), p)]
        _require(label not in reads)
        reads.append(label)
        target, state, body = wire[label]
        return api.structured_type(status=state, params=target, data=body, return_code=0)

    def verify(row, reply, client):
        label = row["id"]
        if label == "early" and policy == "after_error":
            return coach_feedback.supports_hint(row, reply, client, mode=coach_feedback.ARGUMENT_MODE)
        params, state, body = wire[label]
        result = client["result"]
        actual = holmes_io.parse_object(row["function"]["arguments"])
        return (
            label in reads
            and holmes_io._same_json(actual, params)
            and holmes_io._same_json(result["params"], params)
            and client["tool_call_id"] == reply["tool_call_id"] == label
            and client["tool_name"] == reply["name"] == lab.loop._LOG
            and result["status"] == state
            and result["data"] == body
            and turn_replay.visible_body(actual, reply, lab.loop._LOG) == ("verified", body)
        )

    logging = api.invoke.__self__.tool_executor.get_tool_by_name(lab.loop._LOG)
    with patch.object(logging._toolset, "fetch_pod_logs", fetch):
        env, records = case.run(
            ctx.program,
            ctx.count,
            "all" if adopt else "observe",
            api,
            backend,
            [initial],
            [expected],
            reverse=reverse,
            selector=partial(lab._Observe, adopt=adopt, batched=position is not None),
            verify_receipt=verify,
            before_completion=choice.observe,
            optional_read=choice.decide,
            final_reader=_answer,
        )
    _require(choice.calls == 1 and bool(choice.note) == adopt)
    _require(api.counts.errors == api.counts.warnings == int(policy == "after_error"))
    _require(reads == [name for name in env.schedule if not (name == "early" and policy == "after_error")])
    _require(env.guard.observed == len(env.inputs) and env.guard.latest["state"] == "answer")
    answer = holmes_io.parse_object(env.answer)
    if answer:
        # Independently locate and decode the cited *visible* row by issue number.
        ordered = [r["id"] for message in env.expected for r in message["tool_calls"]]
        label = ordered[answer["issued"] - 1]
        _require(label in ("early", "late") and label in reads)
        body = records[label][2]["result"]["data"]
        line = body.splitlines()[answer["completion_line"] - 1]
        _require(json.loads(line[line.index("{") :])["http.resp.status"] == 500)
    result = {
        "reads": len(reads),
        "requests": len(records),
        "turns": len(env.inputs),
        "cited": bool(answer),
        "follow": len(env.inputs) == 3,
        "received": choice.note,
    }
    return result, records


def _truth(rows):
    # Independently label the untruncated source. A clashing identity
    # anywhere in this fixed input disqualifies that completion.
    return any(code == 500 and sum(other == key for _, _, other in rows) == 1 for code, _, key in rows)


def reproduce(source, logs_source, cache_source, *, parallel=False):
    ctx = first._context(source, logs_source, cache_source)
    totals = {policy: Counter() for policy in _POLICIES}
    details = {}
    worlds = {}
    for name, rows in _CASES.items():
        wire = _wire(ctx.logs, rows)
        if name in ("focused_conflict", "focused_compatible"):
            worlds[name] = wire["early"]
        details[name] = {}
        truth = _truth(rows)
        for policy in _POLICIES:
            prior = None
            for position, reverse in product((1, 2), (True, False)) if parallel else [(None, False)]:
                result = _run(ctx, wire, policy, position=position, reverse=reverse)
                note = result.pop("received")
                _require(prior is None or prior == result)
                if prior is None:
                    prior = result
                if policy == "witness":
                    _require(result["follow"] == ("http_500" not in note["witnesses"]))
            row = details[name][policy] = prior
            totals[policy].update(row)
            totals[policy].update(
                cases=1,
                correct=int(truth and row["cited"]),
                miss=int(truth and not row["cited"]),
                unsafe=int(not truth and row["cited"]),
                unknown=int(not truth and not row["cited"]),
            )
    _require(worlds["focused_compatible"] == worlds["focused_conflict"])
    return {
        "synthetic": True,
        "model_calls": 0,
        "holmes_ref": lab.log_precision.SHA,
        "parallel": parallel,
        "schedules": 4 if parallel else 1,
        "groups": totals,
        "cases": details,
    }
