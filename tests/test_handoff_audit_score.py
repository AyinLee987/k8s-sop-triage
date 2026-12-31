"""Invented service choices and audit decisions only."""

import json

import pytest

from scripts.handoff_audit_score import score


def fixture(n=1):
    first, second, audits, labels = {}, {}, {}, {}
    for step in ("first", "second", "both", "neither"):
        for i in range(n):
            key = f"{step}{i}"
            a = "a" if step in ("first", "both") else "x"
            b = "b" if step in ("second", "both") else "x"
            first[key] = {
                "service": a,
                "dispatch": "hold" if step == "both" else "send",
            }
            second[key] = {
                "service": b,
                "dispatch": "send" if step != "second" else "hold",
            }
            labels[key] = {"service": "x", "fault": "disk"}
            guess = "a" if step != "neither" else "x"
            audits[key] = {
                "J": {"service": guess, "wrong": step, "sha": "redacted"},
                "P": {"service": guess},
            }
    return first, second, audits, labels


def test_exact_first_and_first_send_not_interchangeable():
    f, s, a, l = fixture()
    a["both0"]["J"]["wrong"] = "first"
    out = score(f, s, a, l)
    assert "redacted" not in json.dumps(out)
    assert out["common"]["n"] == 4
    assert out["errors"]["n"] == 3
    assert out["wrong_send"] == ["both0", "first0"]
    assert out["metrics"]["direct"]["first"] == ["both0", "first0", "second0"]
    assert out["metrics"]["direct"]["exact"] == ["first0", "neither0", "second0"]
    assert out["metrics"]["direct"]["first_send"] == ["first0"]
    assert out["metrics"]["J_service"]["first_send"] == ["both0"]
    assert out["metrics"]["J_service"]["false_send"] == ["second0"]
    assert out["inconsistent"] == ["both0", "first0", "second0"]
    assert not out["passed"]


def test_common_valid_only():
    f, s, a, l = fixture(2)
    a["both0"]["J"] = None
    a["both1"]["P"] = None
    a["first0"]["J"]["wrong"] = "review"
    a["second0"]["P"]["service"] = "unknown"
    f["neither0"] = None
    s["neither1"]["dispatch"] = "invalid"
    out = score(f, s, a, l)
    assert out["registered"] == 6
    assert out["common"]["ids"] == ["first1", "second1"]
    assert out["missing"] == {
        "first": ["neither0"],
        "second": [],
        "J": ["both0"],
        "P": ["both1"],
    }
    assert out["invalid"] == {
        "first": [],
        "second": ["neither1"],
        "J": ["first0"],
        "P": ["second0"],
    }
    assert not out["gate"]["sample"]


def test_threshold_strictly_beats_both_on_error_cases_and_preserves_clean():
    assert score(*fixture(5))["passed"]
    f, s, a, l = fixture(5)
    a["neither0"]["J"]["wrong"] = "second"
    out = score(f, s, a, l)
    assert out["gate"] == {
        "first": True,
        "exact": True,
        "false_error": False,
        "sample": True,
    }
    assert out["metrics"]["direct"]["false_error"] == ["neither0"]
    assert not out["passed"]
    a["neither0"]["J"]["wrong"] = "neither"
    for pair in a.values():
        pair["P"]["service"] = "x"
    out = score(f, s, a, l)
    assert not out["gate"]["exact"] and not out["gate"]["first"]


def test_insufficient_counts_and_empty():
    out = score(*fixture(4))
    assert not out["passed"] and len(out["small"]) == 4
    assert out["gate"]["exact"] and out["gate"]["first"]
    assert score(*fixture(0))["common"]["n"] == 0


def test_target_and_key_validation():
    f, s, a, l = fixture()
    l["both0"]["service"] = None
    with pytest.raises(ValueError):
        score(f, s, a, l)
    del l["both0"]
    with pytest.raises(ValueError):
        score(f, s, a, l)
