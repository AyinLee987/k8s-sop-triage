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
