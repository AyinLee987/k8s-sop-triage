"""Synthetic, in-memory checks of the prefix experiment. No Holmes installation or files."""

import copy
import json
from collections import Counter
from pathlib import PurePath
from threading import Lock
from types import SimpleNamespace

import pytest

from scripts import log_prefix_repro as replay

TOOL = "fetch_pod_logs"
MISSING = 'Tool call failed: Missing param "namespace"'
DENIED = "Refusing to run this tool call (mock duplicate)"
PRIVATE = "privateSyntheticFilter"
QUERY = {
    "namespace": "boutique",
    "pod_name": "frontend-private-abc",
    "filter": PRIVATE,
    "exclude_filter": None,
    "limit": 17,
    "start_time": "2025-02-01T10:02:03Z",
    "end_time": "2025-02-01T10:03:01Z",
}
BAR = "=" * 80
PAGE = (
    f"private-line\n{BAR}\nLOG QUERY METADATA\n{BAR}\n- Pod: {QUERY['pod_name']}\n- Namespace: boutique\n"
    f"Total logs found before filtering: 1\nDisplay: Showing all 1 logs\n{BAR}"
)
ORIGINAL = object()


def step(args=QUERY, *, params=ORIGINAL, status="success", error=None, name=TOOL):
    raw = args if isinstance(args, str) else json.dumps(args)
    result = {
        "status": status,
        "params": copy.deepcopy(args if params is ORIGINAL else params),
        "error": error,
        "data": "private-payload",
    }
    return name, raw, result, error + ":" if error else PAGE


def target(*, missing=False):
    raw = json.dumps(QUERY).replace(json.dumps(PRIVATE), "" if missing else PRIVATE)
    return step(raw, params={}, status="error", error=MISSING)


def record(*batches):
    messages, calls = [], []
    for batch in batches:
        requests, replies = [], []
        for name, raw, result, text in batch:
            cid = f"private-id-{len(calls)}"
            requests.append({"id": cid, "function": {"name": name, "arguments": raw}})
            replies.append({"role": "tool", "name": name, "tool_call_id": cid, "content": text})
            calls.append({"tool_call_id": cid, "tool_name": name, "result": copy.deepcopy(result)})
        messages.append({"role": "assistant", "tool_calls": requests})
        messages.extend(replies)
    final = json.dumps({"root_causes": [], "not_causes": [], "unexplained": []})
    messages.append({"role": "assistant", "content": final})
    return {"messages": messages, "tool_calls": calls, "result": final, "num_compactions": 0}


def mock_api():
    counts = SimpleNamespace(warnings=0, backend_calls=0, errors=0)
    calls = []

    def guard(name, params, history):
        for previous in history:
            assert set(previous) == {"tool_name", "result"}
            assert set(previous["result"]) == {"params"}
            saved = previous["result"]["params"]
            if previous["tool_name"] == name and saved is not None and saved == params:
                return SimpleNamespace(error=DENIED)
        return None

    def invoke(request, history, **kwargs):
        assert request.function.name == TOOL
        raw = request.function.arguments
        calls.append((raw, history))
        try:
            params = json.loads(raw)
        except json.JSONDecodeError:
            counts.warnings += 1
            params = {}
        error = None
        if blocked := guard(TOOL, params, history):
            error = blocked.error
        elif "namespace" not in params:
            error = MISSING
            counts.errors += 1
        else:
            counts.backend_calls += 1
        status = SimpleNamespace(value="error" if error else "success")
        return SimpleNamespace(
            result=SimpleNamespace(error=error, params=params, status=status),
            to_llm_message=lambda: {"tool_call_id": request.id, "content": error or PAGE},
        )

    return SimpleNamespace(guard=guard, invoke=invoke, calls=calls, counts=counts, lock=Lock())


def both(value):
    return {"earlier_turns": value, "with_peers": value}


@pytest.mark.parametrize("status", ["no_data", "error"])
def test_matching_prior_results_block_even_when_no_logs_were_returned(status):
    prior = step(status=status, error="private-failure" if status == "error" else None)
    result = replay.analyze(mock_api(), record([prior], [target()]))
    assert result["calibration"] == {
        "queries": 2,
        "blocked": 0,
        "inconsistent": 0,
        "peer_sensitive": 0,
        "result_differs": 0,
    }
    [case] = result["cases"]
    assert case["original"] == both("missing_namespace")
    assert case["replace"] == both("repeat_blocked")
    assert case["retry_original"] == case["retry_quoted"] == "repeat_blocked"


@pytest.mark.parametrize(
    "sent,saved,expected",
    [
        (QUERY, None, "reached_backend"),
        (QUERY, {**QUERY, "limit": "17"}, "reached_backend"),
        ({**QUERY, "limit": "17"}, QUERY, "repeat_blocked"),
    ],
)
def test_compare_old_result_params_to_new_raw_json_before_coercion(sent, saved, expected):
    result = replay.analyze(mock_api(), record([step(sent, params=saved)], [target()]))
    assert result["calibration"]["result_differs"] == 1
    [case] = result["cases"]
    assert case["replace"] == both(expected)
    assert case["retry_quoted"] == expected


def test_same_turn_collisions_and_full_batch_retries_are_separate_histories():
    api = mock_api()
    before = [step({}, name="fetch_skill"), step(name="fetch_skill")]
    competing = [target(), step(), step({}, status="error", error=MISSING)]
    raw = record(before, competing)
    original = copy.deepcopy(raw)
    result = replay.analyze(api, raw)
    assert raw == original
    assert result["calibration"] == {
        "queries": 3,
        "blocked": 0,
        "inconsistent": 0,
        "peer_sensitive": 2,
        "result_differs": 0,
    }
    [case] = result["cases"]
    assert (case["previous"], case["parallel"]) == (2, 2)
    assert case["original"] == {"earlier_turns": "missing_namespace", "with_peers": "repeat_blocked"}
    assert case["replace"] == {"earlier_turns": "reached_backend", "with_peers": "repeat_blocked"}
    assert case["retry_quoted"] == case["retry_original"] == "repeat_blocked"
    assert case["later_identical"] == []
    assert Counter(len(h) for _, h in api.calls) == {2: 2, 4: 2, 5: 2}
    assert len({id(h) for _, h in api.calls}) == 6
    for _, history in api.calls:
        assert [c["tool_name"] for c in history[:2]] == ["fetch_skill"] * 2
        if len(history) == 5:
            assert [c["result"]["params"] for c in history[2:]] == [QUERY, {}, {}]


@pytest.mark.parametrize("reverse", [False, True])
def test_later_matching_request_is_not_a_peer_and_can_be_blocked_after_replacement(reverse):
    different = step({**QUERY, "limit": 10})
    later = step(dict(reversed(list(QUERY.items()))))
    raw = record([step({}, name="fetch_skill")], [target()], [different], [later])
    if reverse:
        raw["tool_calls"].reverse()
        raw["analysis"] = raw.pop("result")
        raw["conversation_history"] = raw.pop("messages")
    result = replay.analyze(mock_api(), raw)
    [case] = result["cases"]
    assert case == {
        "call": 3 if reverse else 2,
        "turn": 2,
        "field": "filter",
        "defect": "unquoted",
        "previous": 1,
        "parallel": 0,
        "original": both("missing_namespace"),
        "retry_original": "repeat_blocked",
        "replace": both("reached_backend"),
        "retry_quoted": "reached_backend",
        "later_identical": [{"call": 1 if reverse else 4, "before_blocked": False, "replaced_blocked": True}],
    }


def test_missing_filter_value_never_dispatches_a_guessed_replacement():
    api = mock_api()
    [case] = replay.analyze(api, record([target(missing=True)]))["cases"]
    assert case["defect"] == "missing_value"
    assert case["replace"] is case["retry_quoted"] is None
    assert case["retry_original"] == "repeat_blocked"
    assert len(api.calls) == 2 and api.calls[0][0] == api.calls[1][0]


def test_recorded_refusal_matches_the_guard_even_when_a_peer_was_the_only_possible_duplicate():
    blocked = step(status="error", error=DENIED)
    raw = record([target()], [step(), blocked], [blocked])
    result = replay.analyze(mock_api(), raw)
    assert result["calibration"] == {
        "queries": 4,
        "blocked": 2,
        "inconsistent": 0,
        "peer_sensitive": 2,
        "result_differs": 0,
    }
    assert len(result["cases"]) == 1


@pytest.mark.parametrize("origin", ["none", "previous_turn", "same_batch"])
def test_parallel_refusals_need_a_non_circular_source(origin):
    # Each refusal can appear individually plausible if the other refusal
    # is included in its peers. At least one result must seed the match.
    blocked = step(status="error", error=DENIED)
    source = step(status="no_data")
    batches = [[target()]]
    if origin == "previous_turn":
        batches.append([source])
    peers = [blocked, blocked]
    if origin == "same_batch":
        peers.insert(0, source)
    raw = record(*batches, peers)
    raw["tool_calls"].reverse()
    api = mock_api()
    result = replay.analyze(api, raw)
    assert result["calibration"]["blocked"] == 2
    if origin == "none":
        assert result["calibration"]["inconsistent"] > 0
        assert result["cases"] == api.calls == []
    else:
        assert result["calibration"]["inconsistent"] == 0
        assert len(result["cases"]) == 1


@pytest.mark.parametrize(
    "batches",
    [
        [[step({}, status="error", error=MISSING)], [target()]],
        [[target()], [step()], [step()]],
        [[target()], [step(status="error", error=DENIED)]],
        [[target()], [step()], [step(status="error", error=DENIED + " altered")]],
        [[target()], [step()], [step(status="no_data", error=DENIED)]],
        [[target()], [step()], [step(params=None, status="error", error=DENIED)]],
    ],
)
def test_one_recorded_contradiction_abstains_for_the_entire_run_before_dispatch(batches):
    api = mock_api()
    result = replay.analyze(api, record(*batches))
    assert result["calibration"]["inconsistent"] == 1
    assert result["cases"] == api.calls == []


@pytest.mark.parametrize("compactions", [1, -1, None, False, 0.0])
def test_must_know_there_was_no_compaction(compactions):
    raw = record([target()])
    raw["num_compactions"] = compactions
    with pytest.raises(ValueError):
        replay.analyze(mock_api(), raw)


@pytest.mark.parametrize(
    "issue",
    ["missing_count", "other_result", "params_absent", "params_type", "unlinked", "late", "record_only"],
)
def test_corrupt_history_is_not_an_empty_prefix(issue):
    api = mock_api()
    raw = record([step({}, name="fetch_skill")], [target()])
    other = raw["tool_calls"][0]
    if issue == "missing_count":
        del raw["num_compactions"]
    elif issue == "other_result":
        other["result"] = None
    elif issue == "params_absent":
        del other["result"]["params"]
    elif issue == "params_type":
        other["result"]["params"] = []
    elif issue == "unlinked":
        raw["messages"].pop(1)
    elif issue == "late":
        raw["messages"].insert(2, raw["messages"].pop(1))
    else:
        raw["record_only"] = True
    with pytest.raises(ValueError):
        replay.analyze(api, raw)
    assert not api.calls


def test_a_guard_error_that_returns_none_is_not_evidence_of_a_clear_history():
    api = mock_api()

    def fail_open(*_):
        api.counts.errors += 1

    api.guard = fail_open
    with pytest.raises(ValueError, match="inconclusive"):
        replay.analyze(api, record([target()]))
    assert not api.calls


@pytest.mark.parametrize("counter", ["errors", "warnings", "backend_calls"])
def test_unexpected_dispatch_counts_cannot_be_reported_as_a_successful_replay(counter):
    api = mock_api()
    invoke = api.invoke

    def degraded(*args, **kwargs):
        result = invoke(*args, **kwargs)
        setattr(api.counts, counter, getattr(api.counts, counter) + 1)
        return result

    api.invoke = degraded
    with pytest.raises(ValueError, match="unexpected dispatch"):
        replay.analyze(api, record([target()]))


def test_batch_counts_include_inconsistent_runs_but_no_raw_content(monkeypatch, capsys, caplog):
    paths = [PurePath("synthetic-a.json"), PurePath("synthetic-b.json")]
    data = {
        paths[0]: record([target()], [step()]),
        paths[1]: record([target()], [step(status="error", error=DENIED)]),
    }
    monkeypatch.setattr(replay, "sources", lambda _: paths)
    monkeypatch.setattr(replay, "read_response", data.__getitem__)
    summary = replay.learning(mock_api(), None)
    assert summary["runs"] == 2
    assert summary["calibration"]["queries"] == 4
    assert summary["inconsistent_runs"] == ["synthetic-b"]
    [case] = summary["cases"]
    assert case["source"] == "synthetic-a"
    captured = capsys.readouterr()
    exported = json.dumps(summary) + captured.out + captured.err + caplog.text
    for secret in (PRIVATE, QUERY["pod_name"], QUERY["start_time"], "private-", MISSING, DENIED):
        assert secret not in exported
