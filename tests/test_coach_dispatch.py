"""Dispatch replay uses only fixed requests and immutable archived results."""

import json
from copy import deepcopy

import pytest
from test_coach_adapter import _pair
from test_log_arguments import SECRET

from scripts import coach_dispatch


@pytest.mark.parametrize("kind", ["query", "log", "table"])
def test_history_renderer_cannot_replace_the_client_result_or_modify_the_request(kind):
    worker, call = _pair(kind)
    req = {"id": worker.id, "function": vars(worker.function)}
    before = deepcopy((req, call.to_client_dict(), call.to_llm_message()))
    shown = coach_dispatch._existing(req, call)
    assert coach_dispatch.feedback.visible(req, shown) == (before[-1], True)
    assert before == (req, call.to_client_dict(), call.to_llm_message())


def test_synthetic_requests_include_repeats_and_only_predeclared_fixes():
    cases = list(coach_dispatch._cases())
    assert len(cases) == 9 and sum(len(schedule) for _, schedule, _, _ in cases) == 22
    assert all(schedule[0] == schedule[1] for _, schedule, _, _ in cases)
    assert sum(flag for *_, flag in cases) == 8
    for name, schedule, reply, flag in cases:
        if name == "fetch_pod_logs":
            assert reply is None
            if len(schedule) == 3:
                assert flag and json.loads(schedule[2])["namespace"] == "boutique"
        else:
            assert flag and reply["status"] == "success" and reply["data"]["stderr"]


@pytest.mark.parametrize("error", [False, True])
def test_output_is_exclusive_and_exceptions_stay_private(error, monkeypatch, tmp_path, capsys):
    destination = tmp_path / "summary.json"
    arguments = ["--source", str(tmp_path), "--out", str(destination)]
    calls = []

    def run(path):
        calls.append(path)
        if error:
            raise RuntimeError(SECRET)
        return {"synthetic": {"fixed": True}, "model_calls": 0}

    monkeypatch.setattr(coach_dispatch, "reproduce", run)
    if error:
        with pytest.raises(SystemExit):
            coach_dispatch.main(arguments)
        capture = capsys.readouterr()
        assert not capture.out and SECRET not in capture.err and not destination.exists()
    else:
        assert coach_dispatch.main(arguments) == 0
        data = destination.read_bytes()
        assert json.loads(data)["model_calls"] == 0
        with pytest.raises(SystemExit):
            coach_dispatch.main(arguments)
        assert destination.read_bytes() == data
    assert calls == [tmp_path]


def test_receipt_comparison_needs_no_archived_investigations(tmp_path, monkeypatch):
    out = tmp_path / "receipts.json"
    report = {"synthetic": {"verified_hints": 8}, "model_calls": 0}
    monkeypatch.setattr(coach_dispatch, "reproduce", lambda *_: pytest.fail("unexpected FL replay"))
    monkeypatch.setattr(coach_dispatch, "receipts", lambda _: report)
    args = ["--source", str(tmp_path), "--out", str(out), "--receipts-only"]
    assert coach_dispatch.main(args) == 0 and json.loads(out.read_bytes()) == report


def test_simulated_archive_uses_only_supplied_steps_and_remains_independently_verifiable():
    from test_coach_experiment import tagged

    from triage import coach_experiment, grading_feedback

    sample = tagged()
    by_id = {item["tool_call_id"]: item for item in sample["tool_calls"]}
    replies = {m["tool_call_id"]: m for m in sample["messages"] if m["role"] == "tool"}
    requests = [r for m in sample["messages"] if m["role"] == "assistant" for r in m.get("tool_calls") or []]
    steps = [(req, replies[req["id"]], by_id[req["id"]]) for req in requests]
    data = coach_dispatch._archive(steps)
    data[coach_experiment.MODE] = coach_dispatch.feedback.MODE
    assert grading_feedback.verified_assignment(data)[coach_experiment.COUNT] == 3
    by_id[requests[0]["id"]]["result"]["data"] = "changed"
    assert grading_feedback.verified_assignment(data)[coach_experiment.COUNT] == 3


def test_paired_synthetic_dispatch_uses_two_local_nonzero_step_clocks(monkeypatch):
    import time

    original_time = time.time
    calls = []

    def load(source, *, clock, with_log_line):
        calls.append((source, with_log_line))
        return clock

    monkeypatch.setattr(coach_dispatch.upstream, "load", load)
    left = coach_dispatch._dispatcher("input")
    right = coach_dispatch._dispatcher("input", with_log_line=True)
    assert calls == [("input", False), ("input", True)]
    assert left is not right and time.time is original_time
    start = left.time()
    # A different number of unrelated dispatcher timestamps may intervene.
    for _ in range(50):
        right.time()
    observed = left.time() - start
    start = right.time()
    assert right.time() - start == observed == 1 / 1024


@pytest.mark.parametrize("elapsed", [0.0, 0.0010001659393310547, 1.75])
def test_recorded_elapsed_seconds_are_preserved_verbatim(monkeypatch, elapsed):
    worker, call = _pair("log")
    original = type(call).to_client_dict

    def saved(self):
        data = deepcopy(original(self))
        data["result"]["elapsed_seconds"] = elapsed
        return data

    monkeypatch.setattr(type(call), "to_client_dict", saved)
    monkeypatch.setattr(coach_dispatch, "_dispatcher", lambda *_: pytest.fail("unexpected synthetic clock"))
    request = {"id": worker.id, "function": vars(worker.function)}
    before = call.to_client_dict()
    shown = coach_dispatch._existing(request, call)
    assert coach_dispatch.feedback.visible(request, shown)[1]
    assert call.to_client_dict() == before and before["result"]["elapsed_seconds"] == elapsed
