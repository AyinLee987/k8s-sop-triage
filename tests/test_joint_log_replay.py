"""The same synthetic scorer is independent of the arm and tool success flag."""

from dataclasses import replace

import pytest

from scripts import joint_log_replay as replay

A, B = replay.A, replay.B


def test_visible_pairs_distinguish_duplicates_and_wrong_relationships():
    expected = {(A.trace_id, A.span_id, B.span_id)}
    assert replay.links([B, A, A, B]) == expected
    assert not replay.links([A])
    assert not replay.links([A, replace(B, parent_span_id="8" * 16)])
    assert not replay.links([A, replace(B, span_id=A.span_id)])
    assert not replay.links([A, replace(B, status="success")])
    assert not replay.links([A, replace(B, trace_id="8" * 32)])
    assert len(replay.links([A, B, replace(B, span_id="7" * 16)])) == 2


@pytest.mark.parametrize(
    ("n", "arms"),
    [
        ((0, 0, 0, 1), ["AB"]),
        ((0, 1, 1, 1), ["A", "B"]),
        ((0, 0, 1, 2), ["B"]),
        ((1, 1, 1, 1), ["original"]),
        ((0, 0, 0, 2), []),
    ],
)
def test_minimal_arms_account_for_ambiguity_and_existing_evidence(n, arms):
    assert replay.minimal({arm: {"links": num} for arm, num in zip(replay.ARMS, n, strict=True)}) == arms


def test_no_evidence_transfer_across_arms(monkeypatch):
    calls = []

    def synthetic(api, pod, rows, mode):
        calls.append((pod, mode))
        return ("success", tuple(entry for _, entry in rows)) if mode == "fixed" else ("error", ())

    monkeypatch.setattr(replay, "read", synthetic)
    assert replay.trial(None, replay.CASES["fresh"], "AB")["links"] == 1
    baseline = replay.trial(None, replay.CASES["fresh"], "original")
    assert baseline == {"links": 0, "new_lines": 0, "status": ["error", "error"]}
    assert replay.trial(None, replay.CASES["both_known"], "original")["links"] == 1
    assert len(calls) == 6
