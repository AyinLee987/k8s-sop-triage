"""Do not reclassify conflicting replies as proven argument errors."""

from copy import deepcopy

import pytest
from test_log_feedback import Call, pair
from test_log_prefix_repro import MISSING, mock_api, record, step, target

from scripts import log_prefix_repro
from triage import log_arguments, log_feedback, trajectory

CONDITIONS = [
    ({"status": "error", "error": MISSING, "return_code": 0}, True),
    ({"status": "success"}, False),
    ({"status": "no_data"}, False),
    ({"status": None}, False),
    ({"error": "wrong error"}, False),
    ({"error": 0}, False),
    ({"error": []}, False),
    ({"return_code": 1}, False),
    ({"return_code": False}, False),
    ({"return_code": 0.0}, False),
    ({"return_code": "0"}, False),
]


@pytest.mark.parametrize("entry", ["call", "message"])
@pytest.mark.parametrize("extra,valid", CONDITIONS)
def test_conflicting_failure_does_not_enter_correction_experiment(entry, extra, valid):
    raw = record([step()], [target()])
    where = raw["messages"][3] if entry == "message" else raw["tool_calls"][1]
    where.update(extra)
    saved = deepcopy(raw)
    trace = trajectory.review(raw)
    assert bool(log_arguments.inspect(raw, trace)) is valid
    assert trace["events"][1]["status"] == "error"
    # Even if this source is inconsistent, the guard still saw the original request.
    result = log_prefix_repro.analyze(mock_api(), raw)
    assert result["calibration"]["queries"] == 2
    assert bool(result["cases"]) is valid
    assert raw == saved


@pytest.mark.parametrize("extra,valid", CONDITIONS)
def test_tool_error_hint_cannot_override_a_conflicting_serialized_message(monkeypatch, extra, valid):
    req, call = pair()
    serialize = Call.to_llm_message
    monkeypatch.setattr(Call, "to_llm_message", lambda self: {**serialize(self), **extra})
    original = call.to_llm_message()
    tagged = log_feedback.adapt(lambda *_: call, Call)(None, req)
    message = tagged.to_llm_message()
    assert (message != original) is valid
    assert call.to_llm_message() == original
    assert {k: v for k, v in message.items() if k != "content"} == {
        k: v for k, v in original.items() if k != "content"
    }


@pytest.mark.parametrize("code,valid", [(None, True), (0, True), (1, False), (False, False), ("0", False)])
def test_archive_failure_code_blocks_both_annotation_and_feedback(code, valid):
    raw = record([target()])
    raw["tool_calls"][0]["result"]["return_code"] = code
    assert bool(log_arguments.inspect(raw, trajectory.review(raw))) is valid
    req, call = pair()
    call.result.return_code = code
    tagged = log_feedback.adapt(lambda *_: call, Call)(None, req)
    assert (tagged is not call) is valid
