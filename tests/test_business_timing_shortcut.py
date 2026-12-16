"""Hold total injected waiting time constant without changing visible measurement bands."""

import json

import pytest
from test_business_timing_pairs_capture import manifest, sample

from experiments.business import timing_pairs as pairs
from experiments.business import timing_pairs_capture as capture
from experiments.business import timing_pairs_review as review
from experiments.business import timing_shortcut as shortcut


def matched():
    rows = manifest()
    for code, row in zip(capture.MATCHED_ARMS, rows.values(), strict=True):
        row["sample"] = sample(code, 400_000 if code.startswith("L") else 200_000)
    return rows


@pytest.mark.parametrize("code", capture.MATCHED_ARMS)
def test_only_location_count_changes(code):
    target = capture.MATCHED_ARMS[code]
    other = code.replace("L", "T")
    observed = sample(code, 400000 if code.startswith("L") else 200000)
    assert capture.classify(observed, matched=True) == target
    assert observed["client"]["total_us"] == (1000 if target == "normal" else 401000)
    assert capture.bands(observed) == capture.bands(sample(other))
    if code.startswith("L"):
        assert capture.classify(observed) == "uncertain"
        assert capture.classify(sample(other), matched=True) == "uncertain"


@pytest.mark.parametrize(
    "amount,valid",
    [
        (179999, False),
        (200000, False),
        (359999, False),
        (360000, True),
        (400000, True),
        (480000, True),
        (480001, False),
    ],
)
def test_single_delay_requires_two_waits(amount, valid):
    value = capture.classify(sample("L03", amount, 0), matched=True)
    assert value == ("handler" if valid else "uncertain")


@pytest.mark.parametrize("reverse", [False, True])
def test_controls_cannot_be_reassigned_even_with_new_digest(tmp_path, reverse):
    rows = matched() if reverse else manifest()
    run = tmp_path / "run"
    capture.export(rows, run, matched=reverse)
    fabricated = capture.summary(rows, None, matched=not reverse)
    (run / "local" / "summary.json").write_text(json.dumps(fabricated))
    with pytest.raises(ValueError, match="measurements"):
        review.replay(run)


def test_only_total_time_shortcut_breaks(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    capture.export(manifest(), first)
    capture.export(matched(), second, matched=True)
    result = shortcut.experiment(first, second)
    assert result["same_policy_counts"]
    assert result["matched"]["policy_counts"] == pairs.design()["groups"]["all"]
    for key, rate in (("original", 1), ("matched", 0.5)):
        assert set(result[key]["timing"]) == {"client_total"}
        d = result[key]["timing"]["client_total"]
        assert d["single"]["n"] == 6 and d["pair"]["n"] == 15
        assert d["balanced_accuracy"] == d["ranking"]["auc"] == rate
    with pytest.raises(ValueError, match="protocol"):
        shortcut.experiment(second, first)
    doubled = matched()
    doubled.update({f"{i:032x}": row for i, row in enumerate(matched().values(), 100)})
    capture.export(doubled, tmp_path / "more", matched=True)
    with pytest.raises(ValueError, match="repeat"):
        shortcut.experiment(first, tmp_path / "more")


def test_tied_values_and_threshold_equality():
    d = shortcut.compare([299999999, 300000000], [300000000, 300000001])
    assert d["single_correct"] == 1 and d["pair_correct"] == 2
    assert d["ranking"] == {"pairs": 4, "higher": 3, "equal": 1, "auc": 0.875}
    with pytest.raises(ValueError):
        shortcut.compare([], [2])
