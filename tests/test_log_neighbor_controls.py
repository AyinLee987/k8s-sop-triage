"""Small synthetic checks of the independent nearest-row experiment."""

import json

import pytest

from scripts import log_neighbor_controls as controls
from triage import log_neighbors

LEFT, RIGHT = controls._LEFT, controls._RIGHT


def _batch(*stamps):
    return stamps, controls._nearest(stamps)


def test_display_sorts_rows_keeps_duplicates_and_accepts_either_nearest_tie():
    batch = _batch(RIGHT + 101, LEFT - 1, RIGHT + 1, RIGHT + 101)
    assert batch[1] == {LEFT - 1, RIGHT + 1}
    assert controls._seen(batch, 1, 0, 1)
    assert controls._seen(batch, 0, 1, 1)
    assert not controls._seen(batch, 0, 0, 4)
    assert not controls._seen(batch, 0, 101, 2)
    assert controls._seen(batch, 0, 101, 3)


def test_minimal_safe_width_can_change_with_precision_and_display_cap():
    after = [_batch(RIGHT + 1, RIGHT + 101), _batch(RIGHT + 100, RIGHT + 1000)]
    assert controls._first_safe(after, 1, 1) == {"before_ms": 0, "after_ms": 100}
    assert controls._first_safe(after, 1, 1000) is None
    assert controls._first_safe(after, 2, 1000) == {"before_ms": 0, "after_ms": 1000}
    before = [_batch(LEFT - 1, LEFT - 101), _batch(LEFT - 100, LEFT - 1000)]
    assert controls._first_safe(before, 1, 1000) == {"before_ms": 1000, "after_ms": 0}
    assert controls._first_safe([_batch(LEFT - 30001)], 1, 1) is None
    mixed = [_batch(LEFT - 1, RIGHT + 100), _batch(LEFT - 100, RIGHT + 1)]
    assert controls._first_safe(mixed, 2, 1) is None


@pytest.mark.parametrize("bad", [None, 0, True, LEFT, RIGHT, LEFT + 1])
def test_cannot_start_from_incomplete_or_in_window_evidence(bad):
    with pytest.raises(ValueError):
        log_neighbors.summarize([LEFT - 100, bad], left_ms=LEFT, right_ms=RIGHT, expected=2)


def test_small_matrix_has_both_directions_and_abstentions():
    report = controls.run(quick=True)
    assert report["failures"] == 0
    assert (report["summaries"], report["batches"], report["bounds_checks"]) == (65, 230, 6500)
    assert [
        (s["quantum_ms"], s["before"], s["after"], s["abstentions"], s["display_checks"])
        for s in report["plans"]
    ] == [(1, 56, 52, 22, 388), (1000, 56, 51, 23, 384)]


def test_detects_abstain_all_even_without_unsafe_displays(monkeypatch):
    monkeypatch.setattr(log_neighbors, "suggest", lambda *args, **kwargs: None)
    result = controls.run(quick=True)
    assert result["failures"] == 108 + 107
    assert all(s["missed_suggestions"] > 0 and not s["display_checks"] for s in result["plans"])


def test_detects_eviction_and_optimistic_count_bounds(monkeypatch):
    suggest = log_neighbors.suggest

    def ignore_limit(summary, *, limit, quantum_ms):
        return suggest(summary, limit=100, quantum_ms=quantum_ms)

    monkeypatch.setattr(log_neighbors, "suggest", ignore_limit)
    result = controls.run(quick=True)
    assert all(s["unexpected_suggestions"] > 0 and s["missed_nearest"] > 0 for s in result["plans"])
    monkeypatch.setattr(log_neighbors, "eligible", lambda *args, **kwargs: [0, 0])
    assert controls.run(quick=True)["missed_counts"] > 0


@pytest.mark.parametrize("failures", [0, 1])
def test_cli_reports_disagreement_and_refuses_to_replace_files(monkeypatch, tmp_path, capsys, failures):
    report = {"failures": failures}
    monkeypatch.setattr(controls, "run", lambda: report)
    path = tmp_path / "synthetic.json"
    assert controls.main(["--out", str(path)]) == failures
    assert json.loads(path.read_bytes()) == json.loads(capsys.readouterr().out) == report
    path.write_bytes(b"existing")
    with pytest.raises(SystemExit) as exc:
        controls.main(["--out", str(path)])
    assert exc.value.code == 2 and path.read_bytes() == b"existing"
