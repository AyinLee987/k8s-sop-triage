"""Cross-check the synthetic FIFO trial with a second schedule construction."""

import json
from itertools import combinations

import pytest

from scripts import incident_boundary_sweep as study


def test_all_fifo_schedules_by_selecting_start_positions():
    expected = set()
    for starts in combinations(range(16), 8):
        ends = [t for t in range(16) if t not in starts]
        if all(a < b for a, b in zip(starts, ends, strict=True)):
            order = [None] * 16
            for i, (a, b) in enumerate(zip(starts, ends, strict=True), 1):
                order[a], order[b] = i, -i
            expected.add(tuple(order))
    schedules = list(study.schedules())
    assert len(schedules) == len(expected) == 1430
    assert set(schedules) == expected


def test_replay_known_overlap_and_after_distributions():
    result = study.sweep()
    assert result["verified"] == result["distinct_anonymous"] == 1430
    assert result["distinct_original"] == 1
    assert result["starts_after_first_rejection"] == dict(
        enumerate([1, 7, 27, 75, 165, 297, 429, 429])
    )
    assert result["overlap_pairs"] == dict(
        enumerate(
            [
                1,
                7,
                21,
                41,
                65,
                86,
                102,
                115,
                118,
                118,
                113,
                106,
                96,
                85,
                73,
                63,
                53,
                42,
                34,
                26,
                20,
                15,
                11,
                7,
                5,
                3,
                2,
                1,
                1,
            ]
        )
    )
    assert result["seconds"] >= 0
    public = json.dumps(result)
    assert all(
        x not in public
        for x in ("logs synthetic-", "private-", "session-item-", study.BODY)
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: rows.pop(),
        lambda rows: rows[0].update(extra=1),
        lambda rows: rows[0].update(command="logs synthetic-1"),
        lambda rows: rows[0].update(sha256="a" * 64),
        lambda rows: rows[0].update(end=2),
    ],
)
def test_incomplete_wrong_or_unredacted_rows_rejected(monkeypatch, change):
    original = study.incident_boundaries.project

    def damaged(raw, receipts):
        rows = original(raw, receipts)
        change(rows)
        return rows

    monkeypatch.setattr(study.incident_boundaries, "project", damaged)
    with pytest.raises(ValueError, match="boundaries"):
        study.sweep()


def test_bad_metric_rejected_even_with_right_positions(monkeypatch):
    monkeypatch.setattr(study.incident_boundaries, "counts", lambda rows: (0, 7))
    with pytest.raises(ValueError, match="event order"):
        study.sweep()


def test_schedule_loss_rejected(monkeypatch):
    one = next(study.schedules())
    monkeypatch.setattr(study, "schedules", lambda: [one])
    with pytest.raises(ValueError, match="incomplete FIFO"):
        study.sweep()
