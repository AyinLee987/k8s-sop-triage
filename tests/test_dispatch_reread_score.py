"""Synthetic R411 cases only."""

import json

import pytest

from scripts.dispatch_reread_score import score


def row(target, trace, send, first="a", last="b"):
    return {"a": first, "b": last, "truth": target, "T": trace, "send": send}


def test_budgets_and_paired_service_changes():
    rows = {
        "a": row("a", "a", False),
        "b": row("b", "a", False),
        "c": row("c", "c", False),
        "d": row("b", None, True),
        "e": row("x", "x", True, "x", "x"),
    }
    out = score(rows, {"a": "b", "b": "b", "c": "c", "d": "b"})
    assert json.loads(json.dumps(out)) == out
    assert out["ids"] == list("abcd") and out["advance"]
    methods = out["methods"]
    assert {k: r["calls"] for k, r in methods.items()} == {
        "b": 0,
        "T_b": 0,
        "hold": 3,
        "P": 4,
        "H": 2,
    }
    assert methods["H"]["call_ids"] == ["c", "d"]
    assert methods["T_b"]["service"] == ["a", "d"]
    assert methods["hold"]["service"] == ["b", "c", "d"]
    assert methods["H"]["service"] == ["a", "c", "d"]
    assert methods["H"]["vs_b"]["service"] == {"gain": ["a", "c"], "loss": ["b"]}
    assert methods["H"]["vs_P"]["service"] == {"gain": ["a"], "loss": ["b"]}
    assert methods["H"]["right_send_kept"] == ["d"]


def test_skipped_error_caught_but_not_corrected_by_p_stops():
    out = score({"x": row("c", "b", True)}, {"x": "d"})
    p = out["methods"]["P"]
    assert p["wrong_send_caught"] == p["fortuitous_both"] == ["x"]
    assert p["wrong_send_corrected"] == []
    assert p["exact"] == p["earliest"] == ["x"]
    assert out["methods"]["H"]["wrong_send_missed"] == ["x"]
    assert out["stop"]["skipped_wrong_send"] == ["x"]
    assert not out["advance"]


def test_missing_fails_even_on_skipped_calls_and_no_imputed_preservation():
    rows = {
        "kept": row("b", "b", True),
        "lost": row("b", None, True),
        "wrong": row("a", None, True),
    }
    out = score(rows, dict.fromkeys(rows))
    p, h = out["methods"]["P"], out["methods"]["H"]
    assert p["calls"] == 3 and h["calls"] == 2
    assert p["right_send_kept"] == h["right_send_rejected"] == []
    assert h["right_send_kept"] == ["kept"]
    assert h["wrong_send_missed"] == ["wrong"]
    assert not h["vs_P"]["service"]["gain"]
    assert h["vs_P"]["unpaired"] == sorted(rows)
    assert out["stop"]["missing"] == sorted(rows)
    assert not out["advance"]


def test_rejecting_correct_send_stops_even_on_non_skipped_prompt():
    rows = {"x": row("b", "a", True), "y": row("b", "c", True)}
    out = score(rows, {"x": "b", "y": "c"})
    assert out["stop"]["right_send_rejected"] == ["x", "y"]
    assert not out["advance"]


def test_shared_miss_does_not_trigger_skip_gate():
    rows = {
        "x": row("a", "b", True),
        "y": row("a", None, True),
        "z": row("c", "a", True),
    }
    out = score(rows, {"x": "b", "y": "a", "z": "c"})
    h = out["methods"]["H"]
    assert h["wrong_send_missed"] == ["x"]
    assert h["wrong_send_caught"] == ["y", "z"]
    assert h["wrong_send_corrected"] == ["y"]
    assert out["advance"]


@pytest.mark.parametrize("picks", [{}, {"x": "a", "extra": None}, {"x": ""}])
def test_validates_p_slots(picks):
    with pytest.raises(ValueError):
        score({"x": row("a", None, True)}, picks)
