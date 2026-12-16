"""One mismatch at a time in synthetic tool replies. Preserve chronology, withhold unsupported edits."""

import json
from copy import deepcopy

import pytest
from test_log_stages import page as empty_page
from test_log_stages import record as empty_record
from test_trajectory_review import sidecar_record, two_empty
from test_visible_failures import logs, pair, record

from triage import log_coverage, log_stages, reply_review, wording
from triage.reviewer import candidate, packet, propose, validate
from triage.trajectory import review

TARGETS = ("metrics", "sidecar", "empty", "frontend", "stages")


def _case(target, defect=None):
    if target == "stages":
        raw = empty_record(empty_page())
    elif target == "frontend":
        raw = record([logs(*pair(), omitted=3)], obj="frontend")
    elif target == "empty":
        raw = two_empty()
    else:
        raw = sidecar_record()
    selected = 1 if target in ("sidecar", "empty") else 0
    for index, call in enumerate(raw["tool_calls"]):
        req, reply = raw["messages"][2 * index : 2 * index + 2]
        args = json.loads(req["tool_calls"][0]["function"]["arguments"])
        reply["name"] = call["tool_name"]
        meta = {"tool_name": call["tool_name"], "tool_call_id": call["tool_call_id"]}
        payload = empty_page()[1] if target == "stages" else reply["content"]
        call["result"].update(params=deepcopy(args), data=payload)
        if index == selected:
            if defect == "id":
                meta["tool_call_id"] = "another-call"
            elif defect == "name":
                meta["tool_name"] = "another-tool"
            elif defect == "echo":
                if target == "metrics":
                    args["window_seconds"] += 1
                else:
                    args["namespace"] = "another"
            elif defect in ("pod_name", "namespace"):
                call["result"]["params"][defect] = "another"
        newline = "" if payload.startswith("\n") else "\n"
        reply["content"] = (
            f"Params used for the tool call: {json.dumps(args)}. The tool call output follows on the next line.\n"
            f"tool_call_metadata={json.dumps(meta)}{newline}{payload}"
        )
    return raw, raw["tool_calls"][selected]


def _entry(raw, call, level):
    if level == "message":
        return next(m for m in raw["messages"] if m.get("tool_call_id") == call["tool_call_id"])
    return call if level == "call" else call["result"]


def _check_status(target, raw, call, *, trusted):
    _check(target, raw, trusted=trusted)
    note = reply_review.inspect(raw, review(raw))
    if trusted:
        assert note is None
        return
    i = raw["tool_calls"].index(call) + 1
    assert note["rows"] == [
        {
            "call": i,
            "turn": i,
            "visible_from": i + 1,
            "tool": call["tool_name"],
            "status": call["result"]["status"],
            "reason": "status",
        }
    ]


def _check(target, raw, *, trusted):
    trace = review(raw)
    assert trace["state"] in ("review", "no_flags")
    assert [(e["call"], e["turn"], e["visible_from"]) for e in trace["events"]] == [
        (i, i, i + 1) for i in range(1, len(raw["tool_calls"]) + 1)
    ]
    if target == "stages":
        assert bool(log_stages.inspect(raw, trace)) is trusted
    elif target == "frontend":
        coverage = log_coverage.inspect(raw, trace)
        draft = wording.plan(raw, trace, None, coverage, None)
        assert bool(draft) is trusted
        assert bool(wording.preview(raw, draft)) is trusted
    else:
        code, action = (
            ("empty_logs_exclusion", "reopen") if target == "empty" else ("pod_container_scope", "qualify")
        )
        index, finding = next((i, f) for i, f in enumerate(trace["findings"]) if f["code"] == code)
        assert finding["action"] == (action if trusted else "check")
        task = packet(trace, "ticket")
        assert bool(propose(task)["edits"]) is (trusted and action == "qualify")
        edit = {"finding": index, "decision": action, "calls": finding["calls"]}
        reply = {"digest": task["digest"], "edits": [edit]}
        if trusted:
            validate(task, reply)
        else:
            with pytest.raises(ValueError):
                validate(task, reply)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("defect", [None, "id", "name", "echo"])
def test_inner_identity_and_echo_even_with_matching_outer_id(target, defect):
    raw, _ = _case(target, defect)
    _check(target, raw, trusted=defect is None)


@pytest.mark.parametrize("target", [t for t in TARGETS if t != "metrics"])
@pytest.mark.parametrize("field", ["pod_name", "namespace"])
def test_saved_params_disagree_with_request_and_visible_echo(target, field):
    raw, _ = _case(target, field)
    _check(target, raw, trusted=False)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("level", ["call", "result", "message"])
@pytest.mark.parametrize(
    "code,trusted",
    [(None, True), (0, True), (1, False), (False, False), (0.0, False), ("0", False)],
    ids=["null", "zero", "nonzero", "boolean", "float", "string"],
)
def test_return_code_must_have_an_accepted_value_and_type(target, level, code, trusted):
    raw, call = _case(target)
    _entry(raw, call, level)["return_code"] = code
    _check_status(target, raw, call, trusted=trusted)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("level", ["call", "result", "message"])
def test_explicit_error_blocks_evidence_despite_success_or_no_data(target, level):
    raw, call = _case(target)
    _entry(raw, call, level)["error"] = "synthetic failure"
    _check_status(target, raw, call, trusted=False)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("level", ["call", "message"])
@pytest.mark.parametrize("status", ["success", "no_data", "error", "unknown", " success ", None, False, 0, [], {}])
def test_outer_status_must_match_the_exact_evidence_kind(target, level, status):
    raw, call = _case(target)
    _entry(raw, call, level)["status"] = status
    _check_status(target, raw, call, trusted=status == call["result"]["status"])


@pytest.mark.parametrize("error", [None, False, "", 0, [], {}, " "])
def test_only_known_empty_error_values_preserve_a_visible_reply(error):
    raw, call = _case("frontend")
    _entry(raw, call, "message").update(status="success", return_code=0, error=error)
    _check_status("frontend", raw, call, trusted=error is None or error is False or error == "")


@pytest.mark.parametrize("target", ["metrics", "sidecar", "empty"])
def test_failed_message_invalidates_an_already_authorized_edit(target):
    raw, call = _case(target)
    task = packet(review(raw), "ticket")
    i, finding = next(
        (i, f) for i, f in enumerate(task["trace"]["findings"]) if f["action"] in ("qualify", "reopen")
    )
    edit = {"finding": i, "decision": finding["action"], "calls": finding["calls"]}
    reply = {"digest": task["digest"], "edits": [edit]}
    assert candidate(raw, task, reply)["state"] == "proposed"
    _entry(raw, call, "message")["error"] = "synthetic failure"
    with pytest.raises(ValueError, match="trace has changed"):
        candidate(raw, task, reply)


def test_failed_visible_message_invalidates_an_existing_frontend_preview():
    raw, call = _case("frontend")
    trace = review(raw)
    draft = wording.plan(raw, trace, None, log_coverage.inspect(raw, trace), None)
    assert wording.preview(raw, draft)
    _entry(raw, call, "message")["return_code"] = False
    with pytest.raises(ValueError, match="draft does not match"):
        wording.preview(raw, draft)


def test_swapping_reply_text_between_identical_queries_invalidates_both_inner_ids():
    raw, _ = _case("empty")
    _check("empty", raw, trusted=True)
    first, second = raw["messages"][1], raw["messages"][3]
    first["content"], second["content"] = second["content"], first["content"]
    _check("empty", raw, trusted=False)
