"""Synthetic size refusals are local observations, never evidence about the missing log rows."""

import json
from copy import deepcopy

import pytest
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from scripts import trajectory_timeline
from scripts.trajectory_review import prepare
from triage import log_size, review_notes, timeline_notes, trajectory
from triage.reviewer import packet

_PARAMS = {
    "namespace": "boutique",
    "pod_name": "frontend-private-log-target",
    "start_time": "-3600",
    "end_time": None,
    "filter": "private-needle",
    "exclude_filter": None,
    "limit": 100,
}
_ERROR = (
    "The tool call result is too large to return: 9876543/43210 tokens.\n\n"
    "Try to repeat the query but proactively narrow down the result so that the tool answer "
    "fits within the allowed number of tokens."
)
_ROW = {"call": 1, "turn": 1, "visible_from": 2, "cap": 43210}


def _refusal(error=_ERROR, name="fetch_pod_logs"):
    return result(body=error + ":\n\n", params=dict(_PARAMS), status="error", name=name)


def _record(*batches):
    raw = _raw(*batches or ([_refusal()],))
    for call in raw["tool_calls"]:
        saved = call["result"]
        if saved["status"] == "error":
            saved.update(data=None, return_code=0, error=saved["data"].removesuffix(":\n\n"))
    return raw


def _parts(raw):
    return raw["tool_calls"][0], raw["messages"][2]["tool_calls"][0], raw["messages"][3]


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_report_only_the_verified_cap_and_keep_the_query_private(ending):
    raw = _record([_refusal(_ERROR.replace("\n", ending))])
    trace = trajectory.review(raw)
    original = deepcopy((raw, trace))
    assert log_size.confirmed(*_parts(raw)) == 43210
    view = review_notes.collect(raw, trace)["log_size"]
    assert view == {"version": 1, "rows": [_ROW]}
    text = log_size.markdown(view)
    assert "43,210" in text and "回包 #1" in text and log_size.DETAIL in text and log_size.ADVICE in text
    assert "9876543" not in text and "9,876,543" not in text
    assert (raw, trace) == original


@pytest.mark.parametrize(
    "error",
    [
        _ERROR.replace("9876543", value)
        for value in ("43210", "43209", "0", "-2", "2e8", "09876543", "1000000000")
    ]
    + [
        _ERROR.replace("43210", "0"),
        _ERROR.replace("tokens.", "rows."),
        _ERROR.splitlines()[0],
        _ERROR + "\n",
        "reported: " + _ERROR,
        _ERROR.replace("narrow down", "expand"),
    ],
)
def test_both_copies_of_an_inexact_or_inconsistent_diagnostic_are_still_insufficient(error):
    raw = _record([_refusal(error)])
    assert log_size.confirmed(*_parts(raw)) is None
    assert log_size.inspect(raw, trajectory.review(raw)) is None


@pytest.mark.parametrize(
    "part,key,value",
    [
        ("request", "id", "wrong"),
        ("request", "type", "other"),
        ("function", "name", "another_tool"),
        ("function", "arguments", "{"),
        ("function", "arguments", json.dumps({**_PARAMS, "namespace": "other"})),
        ("call", "tool_name", "another_tool"),
        ("call", "tool_call_id", "wrong"),
        ("call", "content", SECRET),
        ("call", "status", "success"),
        ("call", "return_code", 1),
        ("saved", "error", _ERROR.replace("43210", "56780")),
        ("saved", "params", {**_PARAMS, "limit": 200}),
        ("saved", "status", "no_data"),
        ("saved", "data", SECRET),
        ("saved", "return_code", False),
        ("saved", "images", [SECRET]),
        ("reply", "tool_call_id", "wrong"),
        ("reply", "role", "assistant"),
        ("reply", "error", "different error"),
        ("reply", "return_code", 1),
        ("reply", "data", SECRET),
        ("reply", "content", _ERROR + ":\n\n"),
    ],
)
def test_conflicting_identity_parameters_or_second_result_channel_cannot_certify_refusal(part, key, value):
    raw = _record()
    call, request, reply = _parts(raw)
    sources = {
        "call": call,
        "request": request,
        "reply": reply,
        "function": request["function"],
        "saved": call["result"],
    }
    sources[part][key] = value
    assert log_size.confirmed(call, request, reply) is None


@pytest.mark.parametrize("text", ["43210", "private-needle", SECRET, "fetch_pod_logs", ":\n\n"])
def test_verify_the_exact_visible_body_and_header_even_with_intact_archive(text):
    raw = _record()
    trace = trajectory.review(raw)
    _, _, reply = _parts(raw)
    assert text in reply["content"]
    reply["content"] = reply["content"].replace(text, "other", 1)
    assert log_size.confirmed(*_parts(raw)) is None
    assert log_size.inspect(raw, trace) is None


def test_timeline_orders_by_visibility_and_uses_archive_ids_instead_of_request_or_arrival_order():
    raw = _record([_refusal(), _refusal(_ERROR.replace("43210", "500"))], [result(params=_PARAMS)])
    # The second reply arrives first. The first reply is delayed past the next assistant decision.
    messages = raw["messages"]
    messages.insert(-1, messages.pop(4))
    calls = raw["tool_calls"]
    calls.insert(1, calls.pop(2))
    trace = trajectory.review(raw)
    assert log_size.inspect(raw, trace)["rows"] == [
        {**_ROW, "call": 3, "cap": 500},
        {**_ROW, "visible_from": 3},
    ]
    findings = []
    timeline_notes.extend(raw, trace, findings)
    hints = [x for x in findings if x["code"] == "log_size"]
    assert [(x["focus_turn"], x["calls"]) for x in hints] == [(2, [3]), (3, [1])]
    assert all(x["action"] == "check" and x["suggestion"] is None for x in hints)
    assert all(x["cards"][0]["call"] == x["calls"][0] for x in hints)


def test_do_not_borrow_a_sibling_receipt_or_discard_an_independently_verified_one():
    raw = _record([_refusal(), _refusal()])
    _, _, first_arrival = _parts(raw)
    first_arrival["content"] += "extra"
    assert log_size.inspect(raw, trajectory.review(raw)) == {"version": 1, "rows": [_ROW]}


@pytest.mark.parametrize("damage", ["missing", "duplicate", "timing", "turns", "detached", "record_only"])
def test_reject_incomplete_chronology_and_modified_display_coordinates(damage):
    raw = _record()
    trace = trajectory.review(raw)
    if damage == "missing":
        raw["messages"].pop(3)
    elif damage == "duplicate":
        raw["messages"].insert(3, deepcopy(raw["messages"][3]))
    elif damage == "timing":
        trace["events"][0]["visible_from"] += 1
    elif damage == "turns":
        trace["turns"] = 1
    elif damage == "detached":
        trace["events"][0]["call"] = 9
    else:
        raw["record_only"] = True
    assert log_size.inspect(raw, trace) is None


def _incident(tmp_path, raw):
    raw["analysis"] = raw.pop("result")
    raw["conversation_history"] = raw.pop("messages")
    path = tmp_path / "incident.json"
    path.write_text(json.dumps(raw), encoding="utf8")
    return path


def test_later_success_keeps_the_local_note_without_changing_the_packet_or_baseline(tmp_path):
    raw = _record([_refusal()], [result(params=_PARAMS, body="private-needle")])
    path = _incident(tmp_path, raw)
    trace = trajectory.review(raw)
    assert trace["events"][0]["follow_up"] == 2
    assert log_size.inspect(raw, trace) == {"version": 1, "rows": [_ROW]}
    batch = tmp_path / "batch"
    summary = prepare(path, batch)
    assert summary["log_size_notes"] == 1 and summary["baseline_edits"] == 0
    (exported,) = (batch / "packets").iterdir()
    task = exported.read_text(encoding="utf8")
    ordinary = _record([_refusal("Different error")], [result(params=_PARAMS, body="private-needle")])
    assert (
        json.loads(task) == packet(trace, exported.stem) == packet(trajectory.review(ordinary), exported.stem)
    )
    assert "log_size" not in task and '"cap":' not in task
    local = batch / "local"
    folder = local / exported.stem
    assert json.loads((folder / "log_size.json").read_bytes()) == {"version": 1, "rows": [_ROW]}
    view = trajectory_timeline.collect(path)
    (item,) = [x for x in view["runs"][0]["findings"] if x["code"] == "log_size"]
    assert item["focus_turn"] == 2 and item["calls"] == [1]
    assert view["guide"]["log_size"] == (log_size.TITLE, log_size.ADVICE)
    outputs = [
        (local / "log_size.md").read_text(encoding="utf8"),
        (folder / "review.md").read_text(encoding="utf8"),
        trajectory_timeline.render(view),
    ]
    for text in outputs:
        assert "43,210" in text and (log_size.TITLE in text or json.dumps(log_size.TITLE) in text)
        for marker in (SECRET, _PARAMS["pod_name"], _PARAMS["filter"], "9876543/", "9,876,543", _ERROR):
            assert marker not in text and marker not in task


def test_no_note_for_different_tool_or_successful_body_quoting_the_error(tmp_path):
    raw = _record([_refusal(name="other"), result(body=_ERROR + ":\n\n", params=_PARAMS)])
    path = _incident(tmp_path, raw)
    assert log_size.inspect(raw, trajectory.review(raw)) is None
    assert log_size.markdown(None) == ""
    batch = tmp_path / "batch"
    assert "log_size_notes" not in prepare(path, batch)
    assert not list((batch / "local").rglob("log_size.*"))
    view = trajectory_timeline.collect(path)
    assert not any(x["code"] == "log_size" for x in view["runs"][0]["findings"])
