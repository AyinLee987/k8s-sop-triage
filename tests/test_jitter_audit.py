"""Post-collection safeguards for the R318 timing probe."""

from __future__ import annotations

import json

import pytest

from scripts import jitter_audit as a


@pytest.mark.parametrize(
    "healthy,fast,slow,route",
    [
        (12, 10, 1, "service"),
        (10, 1, 10, "path"),
        (9, 12, 0, None),
        (12, 9, 3, None),
        (11, 3, 9, None),
    ],
)
def test_require_unique_candidate_and_sufficient_pair(healthy, fast, slow, route):
    target = a.fx.NAME
    bins = {
        "healthy": {target: {"fast": healthy}},
        "incident": {target: {"fast": fast, "slow": slow}},
    }
    assert a.route([target], bins) == ([target, route] if route else None)
    for bad in ([], ["unknown"], [target, "adservice"]):
        assert a.route(bad, bins) is None
    for key in bins:
        assert a.route([target], {**bins, key: None}) is None


def test_missing_capture_does_not_override_identity_or_window_checks():
    record = {
        "initial": "0" * 64,
        "final": "0" * 64,
        "begin": 10,
        "end": 200,
        "connections": {"missing": "ValueError"},
    }
    assert a.sample(record, 10, 200) == (None, {"type": "missing"})
    bad = {**record, "connections": {"version": 3, "batch": None}}
    assert a.sample(bad, 10, 200) == (None, {"type": "unverified"})
    with pytest.raises(ValueError):
        a.sample(record, 9, 200)
    with pytest.raises(ValueError):
        a.sample({**record, "final": "1" * 64}, 10, 200)
    with pytest.raises(ValueError):
        a.sample({**record, "connections": {"version": 2}}, 10, 200)


def test_commentary_is_not_a_record_of_internal_state(tmp_path):
    assert a.notes(tmp_path, []) == []
    (tmp_path / "opened").write_text("100")
    rec = {"time": 104, "note": "example"}
    (tmp_path / "visible.jsonl").write_text(json.dumps(rec) + "\n")
    calls = [
        {"n": 1, "at": 2, "duration": 1.8, "digest": "x"},
        {"n": 2, "at": 2, "duration": 1, "absent": True},
        {"n": 3, "at": 3, "duration": 0.996, "digest": "z"},
        {"n": 4, "at": 3, "duration": 1.3, "digest": "y"},
    ]
    assert a.notes(tmp_path, calls) == [
        {"digest": a.h.digest("example"), "at": 4, "returned": [1]}
    ]


def test_no_return_fabricated_when_instrumentation_visible(tmp_path):
    scene = tmp_path / "scenario"
    scene.mkdir()
    (scene / "since").write_text("2026-01-01T00:01:00Z")
    (scene / "until").write_text("2026-01-01T00:04:00Z")
    (scene / "ticket.txt").write_text("delays.json")
    a.h.put(scene / "obs.json", {"p50_ms": 5, "p90_ms": 6, "p99_ms": 7})
    row = {"slot": "scenario", "seats": {"A": "seat"}}
    access, cues = a.evidence(tmp_path, row)
    assert access["leak"] and cues["front"] is None
    assert "note" not in str(access)


def test_later_operator_wait_is_separate_from_window_acceptance():
    cp = {
        "verification_s": 0.31,
        "lead_s": 5.05,
        "entry_wall": 10.25,
        "before": 15.3,
        "after": 144,
        "batch": {"ticks": [[14 * 10**9, 16 * 10**9], [141 * 10**9, 139 * 10**9]]},
    }
    record = a.margins(cp, 10, 170)
    assert (record["host_left"], record["host_right"]) == (5.3, 26)
    assert (record["guest_left"], record["guest_right"]) == (4, 29)
    for delta in ({"verification_s": 6}, {"lead_s": 4.99}, {"entry_wall": 8}):
        with pytest.raises(ValueError):
            a.margins({**cp, **delta}, 10, 170)
    # A late batch still cannot be substituted for the original capture.
    data = {
        "initial": "0" * 64,
        "final": "0" * 64,
        "begin": 10,
        "end": 170,
        "connections": {"version": 4, **cp},
    }
    with pytest.raises(ValueError):
        a.sample(data, 10, 170, case="H01")
