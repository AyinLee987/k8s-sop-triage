"""Aggregate constraints that can be verified without reidentifying any request."""

from copy import deepcopy

import pytest
from test_window_publish import example, load

from triage import sample_match, window_exposure, window_note


@pytest.fixture
def linked():
    record, sample, profile = example()
    view = sample_match.diagnose(record, sample)
    assert window_note.bind(record["before"], view, profile)
    return record["before"], view, deepcopy(profile)


@pytest.mark.parametrize("key", ["requests", "slow", "slow_non_error"])
@pytest.mark.parametrize("label", ["nominal", "sensitivity"])
@pytest.mark.parametrize("change", ["negative", "sum", "type", "extra"])
def test_strict_partition(linked, key, label, change):
    stats, view, profile = linked
    cells = profile[label][key]
    if change == "negative":
        cells["inside"] += 1
        cells["no_id"] -= 1
    elif change == "sum":
        cells["early"] += 1
    elif change == "type":
        cells["crossing"] = True
    else:
        cells["private"] = 0
    assert window_note.bind(stats, view, profile) is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("slow_needs_before", 0),
        ("slow_non_error_needs_before", 0),
        ("sum_before_min_ms", -1),
        ("sum_before_min_ms", 2**63),
        ("slack_ns", False),
        ("slack_ns", 5),
    ],
)
def test_subset_timing_bounds(linked, field, value):
    stats, view, profile = linked
    profile["nominal"][field] = value
    assert window_note.bind(stats, view, profile) is None


@pytest.mark.parametrize(
    "change", ["new_crossing", "new_unknown", "loss_too_small", "changed_version", "extra"]
)
def test_wider_band_never_creates_new_knowledge(linked, change):
    stats, view, profile = linked
    wide = profile["sensitivity"]
    if change in ("new_crossing", "new_unknown"):
        group = wide["requests"]
        group["inside"] -= 1
        group["crossing" if change == "new_crossing" else "no_id"] += 1
        wide["sum_before_min_ms"] = 100
    elif change == "loss_too_small":
        wide["sum_before_min_ms"] += 1
    elif change == "changed_version":
        profile["version"] = True
    else:
        profile["internal"] = True
    assert window_note.bind(stats, view, profile) is None


def test_markdown_cannot_be_injected_or_used_as_its_own_evidence(tmp_path):
    record, sample, _ = example()
    path = sample_match.publish(tmp_path, record, sample)
    (path / "window.md").write_text("UNTRUSTED", encoding="utf8")
    view = sample_match.restore(tmp_path, record)
    note = sample_match.window_report(record, view, directory=tmp_path)
    assert note == load(path / "window.json")
    assert "UNTRUSTED" not in window_note.markdown(note)
    assert sample_match.window_report(dict(record, extra=1), view, directory=tmp_path) is None
    assert sample_match.window_report(record, view, directory=tmp_path, sample=sample) == note
    assert window_note.restore(path, record["before"], dict(view, matched=999)) is None
    (path / "window.json").write_bytes(b" " * 17000)
    assert sample_match.window_report(record, view, directory=tmp_path) is None
    assert sample_match.restore(tmp_path, record) == view


def test_summary_clock_error_does_not_block_ordinary_sample(tmp_path, monkeypatch):
    def fail(*args):
        raise ValueError("synthetic")

    original = window_exposure.capture
    calls = []

    def once(*args):
        calls.append(1)
        return fail(*args) if len(calls) == 1 else original(*args)

    monkeypatch.setattr(window_exposure, "capture", once)
    record, sample, _ = example()
    view = sample_match.diagnose(record, sample)
    assert "matrix" in view
    folder = sample_match.publish(tmp_path, record, sample)
    assert not (folder / "window.json").exists()
    assert sample_match.restore(tmp_path, record) == {**view, "saved": True}
