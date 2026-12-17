"""Exhaust the synthetic correction choices without loading a dispatcher, cluster or jq."""

import json
from collections import Counter
from itertools import chain

import pytest
from test_endpoint_dispatch_repro import _api, _jq
from test_endpoint_feedback import Call, Result

from scripts import tool_intervention as intervention

_SERIAL = (("log_error",), ("query_error",))
# Original plan, earliest injected mistakes, minimal edits to recover both observations.
_CASES = {
    "serial": (_SERIAL, [1], [[1, 2]]),
    "query_first": (_SERIAL[::-1], [1], [[1, 2]]),
    "log_only": ((("query_ok", "log_error"),), [2], [[2]]),
    "query_only": ((("log_ok", "query_error"),), [2], [[2]]),
    "parallel": ((("log_error", "query_error"),), [1, 2], [[1, 2]]),
    "log_recovered": (_SERIAL + (("log_ok",),), [1], [[2]]),
    "query_recovered": (_SERIAL + (("query_ok",),), [1], [[1]]),
    "both_recovered": (_SERIAL + (("log_ok", "query_ok"),), [1], [[]]),
    "clean": ((("log_ok", "query_ok"),), [], [[]]),
}
_PRIVATE = "private-synthetic-tool-output"


def _execute(turns):
    """Repeated successes are refused but cannot erase evidence already observed."""
    seen, blocked = set(), []
    for call, action in enumerate(chain.from_iterable(turns), start=1):
        if action in seen:
            blocked.append(call)
        seen.add(action)
    record = {"turns": turns, "content": _PRIVATE}
    when = {
        step: next((t + 1 for t, turn in enumerate(turns, 1) if step in turn), None)
        for step in ("log_ok", "query_ok")
    }
    return record, {
        "log": "log_ok" in seen,
        "query": "query_ok" in seen,
        "blocked": blocked,
        "complete_from": max(when.values()) if all(when.values()) else None,
    }


def _edited(plan, edits):
    calls = enumerate(chain.from_iterable(plan), start=1)
    changed = (action.replace("_error", "_ok") if call in edits else action for call, action in calls)
    return tuple(tuple(next(changed) for _ in turn) for turn in plan)


def test_every_subset_replays_the_unchanged_suffix_with_original_concurrency(monkeypatch):
    executed, measured = set(), Counter()

    def execute(turns):
        executed.add(turns)
        return _execute(turns)

    def measure(record):
        measured[record["turns"]] += 1
        return [], []

    monkeypatch.setattr(intervention, "_measure", measure)
    report = intervention.study(execute)
    assert isinstance(report["summary"], dict)
    assert _PRIVATE not in json.dumps(report, allow_nan=False)
    assert measured == Counter(plan for plan, _, _ in _CASES.values())
    expected_runs = set()
    for name, (plan, labels, minimal) in _CASES.items():
        case = report["cases"][name]
        assert case["label_calls"] == labels
        assert case["minimal_edits"] == minimal
        choices = {(), (1,), (2,), (1, 2)}
        if name in ("log_only", "query_only"):
            choices = {(), (2,)}
        elif name == "clean":
            choices = {()}
        trials = {tuple(row["edits"]): row for row in case["trials"]}
        assert len(case["trials"]) == len(trials)
        assert trials.keys() == choices
        for edits, row in trials.items():
            turns = _edited(plan, edits)
            expected_runs.add(turns)
            _, expected = _execute(turns)
            assert row["log"] is expected["log"] and row["query"] is expected["query"]
            assert row["complete"] is (expected["log"] and expected["query"])
            assert row["blocked"] == expected["blocked"]
            assert row["complete_from"] == expected["complete_from"]
    assert executed == expected_runs


def test_the_predictors_cannot_choose_the_first_label_or_the_repair_targets(monkeypatch):
    monkeypatch.setattr(intervention, "_measure", lambda record: ([1], [2]))
    initial = intervention.study(_execute)
    monkeypatch.setattr(intervention, "_measure", lambda record: ([], []))
    silent = intervention.study(_execute)
    for name, (_, labels, minimal) in _CASES.items():
        left, right = initial["cases"][name], silent["cases"][name]
        assert (left["baseline_calls"], left["evidence_calls"]) == ([1], [2])
        assert (right["baseline_calls"], right["evidence_calls"]) == ([], [])
        assert left["label_calls"] == right["label_calls"] == labels
        assert left["minimal_edits"] == right["minimal_edits"] == minimal


def test_cli_refuses_to_replace_a_result_before_loading_any_executor(tmp_path, monkeypatch):
    out = tmp_path / "saved.json"
    args = ["--source", str(tmp_path / "absent-source"), "--jq", str(tmp_path / "absent-jq"), "--out", str(out)]
    result = {"summary": {"synthetic": True}, "cases": {}}
    monkeypatch.setattr(intervention, "reproduce", lambda source, jq: result)
    assert intervention.main(args) == 0
    saved = out.read_bytes()
    assert json.loads(saved) == result
    monkeypatch.setattr(
        intervention, "reproduce", lambda *args, **kwargs: pytest.fail("must refuse before execution")
    )
    with pytest.raises(SystemExit) as exc:
        intervention.main(args)
    assert exc.value.code == 2
    assert out.read_bytes() == saved


def _log_reply(api, request, history):
    name = request["function"]["name"]
    try:
        params = json.loads(request["function"]["arguments"])
    except json.JSONDecodeError:
        params = {}
    repeat = any(c["tool_name"] == name and c["result"]["params"] == params for c in history)
    error = 'Tool call failed: Missing param "namespace"' if not params else None
    if repeat:
        error = "Refusing to run this tool call (test)"
    result = Result("error" if error else "success", params, "" if error else intervention._PAGE)
    call = Call(request["id"], name, result)
    result.error = error
    if error:
        result.return_code = None
    client, reply = call.to_client_dict(), call.to_llm_message()
    if error:
        meta = {k: client[k] for k in ("tool_name", "tool_call_id")}
        reply["content"] = "tool_call_metadata=" + json.dumps(meta) + error + ":\n\n"
    return reply, client


def _runtime():
    api = _api()
    api.invoke.__self__.tool_executor.get_tool_by_name = lambda *_: None
    return api


def _include_refusal(monkeypatch):
    # The endpoint test double omits error text on repeated calls. Holmes
    # serializes this diagnostic after the invocation header.
    original = Call.to_llm_message

    def with_failure(self):
        message = original(self)
        if self.result.error:
            message["content"] += self.result.error + ":\n\n"
        return message

    monkeypatch.setattr(Call, "to_llm_message", with_failure)


def test_real_detectors_and_synthetic_dispatch_agree_with_independently_injected_calls(monkeypatch):
    api = _runtime()
    _include_refusal(monkeypatch)
    monkeypatch.setattr(intervention, "_send_log", _log_reply)
    result = intervention.study(lambda turns: intervention._execute(api, _jq, turns))
    assert result["summary"] == {
        "cases": 9,
        "trials": 29,
        "with_faults": 8,
        "baseline_first_exact": 5,
        "evidence_first_exact": 8,
        "already_complete_with_faults": 1,
        "incomplete": 7,
        "some_edit_sufficient": 7,
        "first_group_sufficient": 4,
        "refused_repeats": 8,
    }
    for case, (_, labels, edits) in _CASES.items():
        row = result["cases"][case]
        assert row["label_calls"] == row["evidence_calls"] == labels
        assert row["minimal_edits"] == edits
    recovered = result["cases"]["both_recovered"]["trials"]
    assert [row["complete_from"] for row in recovered] == [4, 4, 4, 3]
    assert recovered[-1]["blocked"] == [3, 4]
    for token in ("192.0.2.", "2001:db8", ".items", "synthetic-", intervention._LINE, "namespace"):
        assert token not in json.dumps(result)


@pytest.mark.parametrize("action", ["query_ok", "log_ok"])
@pytest.mark.parametrize("damage", ["archive", "echo", "both_bodies", "call_id", "picture", "error", "code"])
def test_a_success_without_target_evidence_must_not_be_counted(action, damage):
    api = _runtime()
    if action == "query_ok":
        request = intervention.endpoint._request(1, intervention.endpoint._CORRECT)
        reply, client = intervention._send_query(api, _jq, request, [], False)
    else:
        request = intervention._log_request(1, action)
        reply, client = _log_reply(api, request, [])
    assert intervention._observe(request, reply, client, action, False) == action.split("_")[0]
    result = client["result"]
    if damage == "archive":
        result["data"] = _PRIVATE
    elif damage == "echo":
        reply["content"] = reply["content"].replace("boutique", _PRIVATE, 1)
    elif damage == "both_bodies":
        target = "192.0.2.1" if action == "query_ok" else "quantity=1"
        reply["content"] = reply["content"].replace(target, _PRIVATE)
        result["data"] = result["data"].replace(target, _PRIVATE)
    elif damage == "call_id":
        reply["tool_call_id"] = _PRIVATE
    elif damage == "picture":
        result["images"] = [_PRIVATE]
    elif damage == "error":
        client["error"] = _PRIVATE
    else:
        result["return_code"] = False
    with pytest.raises(ValueError, match="unexpected intervention outcome"):
        intervention._observe(request, reply, client, action, False)


def test_empty_solution_dominates_every_larger_solution_and_alternatives_survive():
    trials = [{"edits": t, "complete": True} for t in ([2], [1, 3], [2, 3], [1, 2, 3])]
    assert intervention._minimal(trials) == [[2], [1, 3]]
    assert intervention._minimal([*trials, {"edits": [], "complete": True}]) == [[]]
    assert intervention._minimal([{"edits": [], "complete": False}]) == []


def test_dispatch_error_leaves_no_partial_output_or_input_in_console(tmp_path, monkeypatch, capsys):
    out = tmp_path / "result.json"

    def fail(*_):
        raise RuntimeError(_PRIVATE)

    monkeypatch.setattr(intervention, "reproduce", fail)
    with pytest.raises(SystemExit) as exc:
        intervention.main(["--source", _PRIVATE, "--jq", _PRIVATE, "--out", str(out)])
    streams = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists() and not streams.out and _PRIVATE not in streams.err


@pytest.mark.parametrize("action", ["query_ok", "query_error"])
@pytest.mark.parametrize(
    "field,value",
    [
        ("namespace", "other"),
        ("api_version", "discovery.k8s.io/v1beta1"),
        ("resource", "other"),
        ("label_selector", "other"),
        ("field_selector", "other"),
        ("notes", ["partial"]),
        ("total_items_processed", 10),
        ("total_items_processed", 3.0),
        ("matches_found", 2.0),
        ("extra", 1),
        ("stderr", False),
    ],
)
def test_identical_reply_and_archive_cannot_override_the_query_contract(action, field, value):
    expr = intervention.endpoint._CORRECT if action == "query_ok" else intervention.endpoint._REPEATED
    request = intervention.endpoint._request(1, expr)
    reply, client = intervention._send_query(_runtime(), _jq, request, [], False)
    expected = "query" if action == "query_ok" else None
    assert intervention._observe(request, reply, client, action, False) == expected
    original = client["result"]["data"]
    data = json.loads(original)
    target = data["scope"] if field in data["scope"] else data
    target[field] = value
    changed = json.dumps(data)
    assert reply["content"].endswith(original)
    reply["content"] = reply["content"].removesuffix(original) + changed
    client["result"]["data"] = changed
    with pytest.raises(ValueError, match="unexpected intervention outcome"):
        intervention._observe(request, reply, client, action, False)


@pytest.mark.parametrize("action", ["query_ok", "log_ok"])
@pytest.mark.parametrize("issue", ["both_arguments", "role", "nested_id", "second_channel", "wrong_arm"])
def test_an_internally_consistent_wrong_request_is_not_the_assigned_intervention(action, issue):
    if action == "query_ok":
        request = intervention.endpoint._request(1, intervention.endpoint._CORRECT)
        reply, client = intervention._send_query(_runtime(), _jq, request, [], False)
    else:
        request = intervention._log_request(1, action)
        reply, client = _log_reply(_runtime(), request, [])
    if issue == "both_arguments":
        args = request["function"]["arguments"]
        request["function"]["arguments"] = args.replace("boutique", "other")
        client["result"]["params"]["namespace"] = "other"
        reply["content"] = reply["content"].replace("boutique", "other", 1)
    elif issue == "role":
        reply["role"] = "assistant"
    elif issue == "nested_id":
        client["result"]["tool_call_id"] = "wrong"
    elif issue == "second_channel":
        client["data"] = "wrong"
    else:
        action = "log_ok" if action == "query_ok" else "query_ok"
    with pytest.raises(ValueError, match="unexpected intervention outcome"):
        intervention._observe(request, reply, client, action, False)
