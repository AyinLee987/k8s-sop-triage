"""In-memory tests of batch transport, independent of the quote diagnosis."""

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest
import test_quote_probe_dispatch as harness
from test_quote_linked import panel

from scripts import quote_probe_dispatch as dispatch
from triage.log_preview import split_output

logs = harness.logs


def _lines(count=8):
    block = panel()[0][0]["lines"][12:16]
    return [line.replace("example-4", f"batch-{i}") for i in range(count) for line in block]


def _echo(ids):
    return {"rows": [{"request": key} for key in ids]}


def _restored(runner):
    assert runner.backend.fetch_pod_logs is None
    assert runner.tool_executor.get_tool_by_name is runner.lookup


@pytest.mark.parametrize("count", [8, 38])
def test_frontend_retains_every_error_and_completion_and_batch_preserves_order(logs, count):
    api, runner = harness.boundary()
    lines = _lines(count)
    expected = [line for i, line in enumerate(lines) if i % 4 >= 2]
    session = dispatch.BatchSession(api, logs, lines)
    lines.reverse()
    session.frontend()
    first = session.history[0]["result"]
    assert first["params"]["limit"] == 100
    assert split_output(first["data"])[0].splitlines() == expected
    assert session.messages[1]["content"].endswith(first["data"])
    requested = [f"batch-{count - 1}", "batch-0", "batch-3"]
    initial = requested.copy()
    original = _echo(initial)

    def read(ids):
        assert ids == initial and ids is not requested
        ids.clear()
        return original

    result = session.batch(requested, read)
    assert result == original and requested == initial
    params = {"requests": json.dumps(initial, separators=(",", ":"))}
    assert runner.reads == [params]
    request = session.messages[2]["tool_calls"][0]
    assert request["function"]["name"] == "local_quote_batch"
    assert json.loads(request["function"]["arguments"]) == params
    saved = session.history[1]["result"]
    assert saved["params"] == params and json.loads(saved["data"]) == result
    assert session.messages[3]["content"].endswith(saved["data"])
    original["rows"].clear()
    assert result == _echo(initial)
    assert session.reads == 2
    _restored(runner)


def test_repeat_requires_the_same_order_and_a_success_in_this_session(logs):
    api, runner = harness.boundary()
    a, b = (dispatch.BatchSession(api, logs, _lines(n)) for n in (8, 38))
    ids = ["batch-6", "batch-2"]
    never = Mock(side_effect=AssertionError("unexpected backend call"))
    with pytest.raises(ValueError):
        a.batch(ids, never)
    a.frontend()
    assert a.batch(ids, _echo) == _echo(ids)
    b.frontend()
    for session, order in [(b, ids), (a, ids[::-1])]:
        with pytest.raises(ValueError):
            session.batch(order, never, blocked=True)
    assert not runner.repeats
    assert b.batch(ids, _echo) == _echo(ids)
    other = deepcopy((b.history, b.messages))
    assert a.batch(ids[::-1], _echo) == _echo(ids[::-1])
    assert a.batch(ids, never, blocked=True) is None
    assert (b.history, b.messages) == other
    assert a.reads == 3 and len(a.history) == 4 and len(a.messages) == 8
    assert a.history[-1]["result"]["status"] == "error"
    assert a.messages[-1]["content"].endswith(dispatch.log_retry.REPEAT_TEXT + ":\n\n")
    assert len(runner.reads) == 3 and runner.repeats == 1
    never.assert_not_called()
    _restored(runner)


def test_single_and_batch_captures_cannot_be_exchanged_or_partially_rendered(logs):
    api, runner = harness.boundary()
    with pytest.raises(ValueError):
        dispatch.BatchSession(api, logs, panel()[0][0]["lines"])
    with pytest.raises(ValueError):
        dispatch.Session(api, logs, _lines())
    lines = _lines()
    lines[2] = lines[0]
    session = dispatch.BatchSession(api, logs, lines)
    with pytest.raises(ValueError):
        session.frontend()
    assert not session.messages and not session.history
    _restored(runner)


def test_invalid_arguments_never_reach_the_reader(logs):
    api, runner = harness.boundary()
    session = dispatch.BatchSession(api, logs, _lines())
    session.frontend()
    read = Mock()
    for bad in (None, [], "x", ("x",), [""], ["a b"], ["x\t"], [1], ["x", "x"], list(map(str, range(65)))):
        with pytest.raises(ValueError):
            session.batch(bad, read)
    with pytest.raises(ValueError):
        session.batch(["batch-1"], read, blocked=0)
    with pytest.raises(ValueError):
        session.frontend()
    read.assert_not_called()
    assert session.reads == 1 and len(session.history) == 1 and not runner.reads
    _restored(runner)


@pytest.mark.parametrize("bad", [None, [], {}, {"rows": [], "case": 1}, {"rows": {}}, {"rows": [None]}])
def test_only_a_rows_envelope_can_be_published(logs, bad):
    api, runner = harness.boundary()
    session = dispatch.BatchSession(api, logs, _lines())
    session.frontend()
    before = deepcopy((session.messages, session.history))
    with pytest.raises(ValueError):
        session.batch(["batch-3"], lambda _: bad)
    assert (session.messages, session.history) == before
    _restored(runner)


def test_refused_read_cannot_authorize_a_later_repeat(logs):
    api, runner = harness.boundary()
    session = dispatch.BatchSession(api, logs, _lines())
    session.frontend()
    ids = ["batch-2"]
    denied = Mock(side_effect=PermissionError)
    with pytest.raises(PermissionError):
        session.batch(ids, denied)
    _restored(runner)
    with pytest.raises(ValueError):
        session.batch(ids, denied, blocked=True)
    denied.assert_called_once_with(ids)
    assert session.reads == 2 and len(session.history) == 1 and not runner.repeats
    assert session.batch(ids, _echo) == _echo(ids)
    _restored(runner)


@pytest.mark.parametrize("side", ["request", "reply"])
def test_same_ids_reordered_in_transit_are_detected_even_if_both_reply_channels_agree(logs, side):
    api, runner = harness.boundary()
    session = dispatch.BatchSession(api, logs, _lines())
    session.frontend()
    ids = ["batch-3", "batch-1"]
    invoke = runner.invoke

    def reorder(self, request, history, trace_span):
        if side == "request":
            request.function.arguments = json.dumps({"requests": json.dumps(ids[::-1], separators=(",", ":"))})
        call = invoke(request, history, trace_span)
        if side == "reply":
            call.body = call.data["result"]["data"] = json.dumps(_echo(ids[::-1]), separators=(",", ":"))
        return call

    api.invoke = reorder.__get__(runner)
    read = Mock(side_effect=_echo)
    with pytest.raises(ValueError):
        session.batch(ids, read)
    assert read.call_count == int(side == "reply")
    assert len(session.history) == 1 and len(session.messages) == 2
    _restored(runner)


@pytest.mark.parametrize(
    "issue",
    [
        "param",
        "params",
        "id",
        "context",
        "history",
        "body",
        "response",
        "dual",
        "twice",
        "reenter",
        "false_block",
        "other_failure",
    ],
)
def test_tampered_dispatch_never_publishes_evidence_or_keeps_the_hook(logs, issue):
    api, runner = harness.boundary(issue)
    session = dispatch.BatchSession(api, logs, _lines())
    session.frontend()
    ids = ["batch-7", "batch-1"]
    blocked = issue in ("reenter", "false_block", "other_failure")
    if blocked:
        assert session.batch(ids, _echo) == _echo(ids)
    before = deepcopy((session.messages, session.history))
    read = Mock(side_effect=_echo)
    with pytest.raises(ValueError):
        session.batch(ids, read, blocked=blocked)
    assert (session.messages, session.history) == before
    assert read.call_count == (0 if blocked or issue in ("param", "context") else 1)
    _restored(runner)
