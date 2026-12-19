"""Compare the receiver's legacy projection without emitting any reports."""

import hashlib
import json

import pytest

from scripts import alert_rejection_replay as replay


@pytest.mark.parametrize(
    "text,expected",
    [
        ('{"root_causes":[]}', "complete"),
        ("plain text", "unstructured"),
        ('{"root_causes":[', "malformed"),
        ('```json\n{"root_causes":[]}\n```\nprivate', "nonfinal"),
        ('{"error":"private"}', "reported_error"),
        ('{"finish_reason":"length"}', "incomplete_answer"),
    ],
)
def test_projection_preserves_pre_change_values(text, expected):
    status, fields = replay._project(text)
    assert status == expected and "tool_calls_provided" not in fields
    if expected in ("complete", "unstructured"):
        assert fields["analysis"] == text and fields["tool_calls"] == []
        assert bool(fields["answer"]) == (expected == "complete")
    else:
        assert fields == {"error": "HolmesGPT: invalid final diagnosis"}


def test_envelope_failure_cannot_count_as_a_format_problem():
    with pytest.raises(ValueError):
        replay._project("")


def test_projection_detects_changed_body_even_when_aggregates_are_identical(monkeypatch):
    labels = ['{"root_causes":[]}'] * 20 + ['{"root_causes":'] * 2 + ["```json\n{}\n```\nprivate"] * 2

    def examples():
        for i, text in enumerate(labels):
            yield f"private-{i}", [{"role": "assistant", "content": text}], []

    monkeypatch.setattr(replay.redecision, "histories", examples)
    flags = {16, 17, 18, 19, 20, 21}

    def positions():
        for i in range(24):
            yield [] if i in flags else [{"issued": 1}]

    monkeypatch.setattr(replay.decision_drift, "locate", lambda *args, **kwargs: {"last": "answer"})
    iterator = positions()
    monkeypatch.setattr(replay.decision_drift, "first_verified", lambda _: next(iterator))
    original = b"".join(
        replay._line(name, replay._project(row[0]["content"])[1]) for name, row, _ in examples()
    )
    monkeypatch.setattr(replay, "_ORIGINAL", hashlib.sha256(original).hexdigest())
    result = replay.verify()
    assert "private" not in json.dumps(result)
    assert result["legacy_output_matches"]
    labels[1] = '{"root_causes":[],"explanation":"changed"}'
    iterator = positions()
    with pytest.raises(ValueError):
        replay.verify()
