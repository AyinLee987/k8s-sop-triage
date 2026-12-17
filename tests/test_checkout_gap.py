"""Deterministic threshold and single-clock controls. No Go compiler or private incident required."""

from itertools import accumulate

import pytest

from experiments.business import checkout_gap as trial

MS = 1_000_000


def _points(*stages):
    return list(accumulate((v * MS for v in stages), initial=3 * MS))


@pytest.mark.parametrize("position", range(4))
@pytest.mark.parametrize("pause", [30, 50, 200])
def test_moving_wait_does_not_assign_any_elapsed_time_to_the_network(position, pause):
    times = [0] * 4
    times[position] = pause
    data = trial.measure(_points(*times))
    assert data["signal"] == trial._STAGES[position] and "network" not in str(data)
    parts = data["ns"]
    assert parts["gap"] == (pause * MS if position < 3 else 0)
    assert parts["gap_outside_checkout"] == (pause * MS if position in (0, 2) else 0)
    assert parts["checkout"] + parts["gap_outside_checkout"] == parts["gap"]
    assert parts["order"] == (3 + pause) * MS


@pytest.mark.parametrize(
    "stages,expected",
    [
        ((0, 0, 0, 0), "below_cutoff"),
        ((10, 9, 10, 60), "after_entry"),
        ((10, 10, 10, 60), "mixed"),
        ((10, 10, 10, 0), "mixed"),
        ((30, 30, 30, 0), "mixed"),
        ((0, 30, 0, 30), "mixed"),
        ((29, 0, 0, 0), "below_cutoff"),
    ],
)
def test_mixed_and_unresolved_intervals_keep_their_scope(stages, expected):
    assert trial.measure(_points(*stages))["signal"] == expected


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [1, 1, 1, 1],
        [0, 1, 1, 1, 1, 1],
        [0, 0, 0, False, 0],
        [0.0] * 5,
        [-1, 0, 1, 2, 3],
        [1, 2, 4, 3, 5],
        [0, 0, 0, 0, 5000000000],
        None,
    ],
)
def test_only_five_monotonic_offsets_inside_the_timeout_are_accepted(bad):
    with pytest.raises(ValueError):
        trial.measure(bad)


def test_rotation_and_observed_location_are_independent():
    rows = []
    for rotation in range(5):
        for i in range(5):
            arm = (rotation + i) % 5
            stages = [0, 0, 0, 0]
            if arm:
                stages[arm - 1] = 50
            rows.append(_points(*stages))
    data = trial.summarize(rows)
    for name, group in data.items():
        assert group["signals"] == {name if name != "control" else "below_cutoff": 5}
        assert group["tied_gap"] == (5 if name in ("control", "after_entry") else 0)
    rows[2] = _points(0, 0, 50, 0)
    bad = trial.summarize(rows)
    assert bad["checkout"]["signals"] == {"checkout": 4, "charge_start": 1}
    with pytest.raises(ValueError):
        trial.summarize(rows[:-1])


def test_report_cannot_be_created_from_missing_sources(tmp_path, capsys):
    with pytest.raises(SystemExit) as issue:
        trial.main(["--source", str(tmp_path)])
    assert issue.value.code == 2
    streams = capsys.readouterr()
    assert not streams.out and str(tmp_path) not in streams.err
