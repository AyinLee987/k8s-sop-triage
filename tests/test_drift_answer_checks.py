"""An empty action list alone says nothing about which answer readers could run."""

import io
import json
from copy import deepcopy

import pytest
from test_decision_series import EXACT, _pending, root
from test_decision_stream import _BAD
from test_diagnosis_draft import answer, broken, example
from test_drift_step_links import _linked, _sample
from test_drift_step_stream import _line, _serve

from scripts import decision_stream
from triage import decision_format, drift_prompt


def _checks(*items):
    out = io.BytesIO()
    assert (
        decision_stream.serve(io.BytesIO(b"\n".join(items)), out, verified_step="with-checks", limit=1000000)
        == 0
    )
    data = out.getvalue()
    assert not any(
        key in data
        for key in (
            b"private",
            b"reasoning_content",
            b"tool_call_id",
            b"provider_specific_fields",
            b"token_count",
        )
    )
    rows = [json.loads(line) for line in data.splitlines()]
    assert [row["sequence"] for row in rows] == list(range(1, len(items) + 1))
    return [row["review"] for row in rows]


def _message(text):
    return {"role": "assistant", "content": text, "reasoning_content": "private", "token_count": 5}


def _wire(text):
    return _line([_message(text)], "answer")


def test_same_empty_actions_for_different_reader_states_and_recovery():
    text = answer(json.dumps(example()))
    lines = [
        _wire(text),
        _wire(answer(broken())),
        _wire(text + "\n撤回"),
        _wire(text + "\n" + text),
        _wire('{"root_causes":[{"object":"private"}]}'),
        _wire("private" + " " * 131072),
        _wire(text),
    ]
    results = _checks(*lines)
    assert results[0] == results[-1]
    assert not any(row["phase_actions"] for row in results)
    good, bad, trailing, multiple, partial, long, _ = [r.pop("answer_checks")["format"] for r in results]
    assert results[:5] == _serve(*lines[:5])
    assert results[5] == results[0] == results[6]
    assert good["readable"] and good["scope_supported"] and good["batch"] == "complete"
    assert bad["final"] == "malformed" and not bad["readable"]
    hint = bad["punctuation"]
    assert 0 < len(hint["locations"]) <= 12
    assert all(set(p) == {"line", "column"} for p in hint["locations"])
    assert trailing["final"] == "nonfinal" and "punctuation" not in trailing
    assert multiple["readable"] and multiple["framing"] == "multiple" and not multiple["scope_supported"]
    assert partial["readable"] and partial["framing"] == "bare" and partial["batch"] == "invalid_claims"
    assert long == {"state": "not_checked", "reason": "length"}


def test_checked_does_not_imply_success_or_eligibility():
    [result] = _checks(_wire("private"))
    status = result["answer_checks"]["format"]
    assert status["state"] == "checked" and status["final"] == "unstructured"
    assert not status["readable"] and status["v4_filter"] is None


def test_unsupported_format_is_distinct_from_a_structurally_invalid_packet(monkeypatch):
    monkeypatch.setattr(decision_format, "inspect", lambda msg: None)
    [ok, bad, wrong, forged] = _checks(
        _wire("private"),
        _line([{**_message("private"), "signature": "private"}], "answer"),
        _line([_message("private")], "tools"),
        _line([_message("private")], "answer", answer_checks={}),
    )
    assert ok["answer_checks"]["format"] == {"state": "not_checked", "reason": "unsupported"}
    assert bad == wrong == forged == _BAD


def test_new_mode_preserves_actions_links_and_read_only_prefix():
    h = _sample()
    inputs = [_line(h[:5], "tools"), _line(h[:4], "replies")]
    assert _checks(*inputs) == _linked(*inputs)
    assert all(item["state"] == "ready" for item in _checks(*inputs))
    assert _checks(inputs[0])[0]["links"]
    final = [_pending(root(explains=EXACT))]
    before = deepcopy(final)
    row = drift_prompt.verified_step(final, phase="answer", compacted=False, with_checks=True)
    assert final == before and row.pop("answer_checks")["format"]["readable"]
    assert row == drift_prompt.verified_step(final, phase="answer", compacted=False)
    assert row["phase_actions"][0]["kind"] == "median_conflict"


@pytest.mark.parametrize("option", [None, 1, [], "yes"])
def test_invalid_check_flag_never_activates(option):
    with pytest.raises(ValueError):
        drift_prompt.verified_step([_message("private")], phase="answer", compacted=False, with_checks=option)
    with pytest.raises(ValueError):
        decision_stream.serve(
            io.BytesIO(), io.BytesIO(), verified_batch="current", verified_step="with-checks", limit=1
        )
