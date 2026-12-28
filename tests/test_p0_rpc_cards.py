"""Projection tests only. No decision policy or model under test."""

from collections import Counter
from itertools import pairwise

import pytest

from experiments.business import currency_overlap, currency_recheck
from scripts import p0_rpc_cards as cards
from triage.interval_coverage import longest_gap


def _row(ticks):
    return {
        "probe": "direct",
        "pair": [
            {"key": "a", "send": 1, "done": 12, "elapsed": 11.001},
            {"key": "b", "send": 4, "done": 20, "elapsed": 16},
        ],
        "check": {"key": "direct", "send": 110, "done": 131, "elapsed": 21},
        "early": 256.789,
        "callbacks": ticks,
        "recorded": len(ticks),
    }


def test_only_explicit_fields_reach_the_actor():
    row = _row([-10, 0, 3, 7, 12, 50, 101, 132])
    expected = cards.project(row)
    row.update(
        mode="do-not-send", zone="hidden", lag=0, seen={"hidden": 1}, filename="private"
    )
    for req in [*row["pair"], row["check"]]:
        req["note"] = "private"
    obs, pages = cards.project(row)
    assert (obs, pages) == expected
    assert obs == {
        "pair": [
            {"send": 1.0, "done": 12.0, "elapsed": 11.001},
            {"send": 4.0, "done": 20.0, "elapsed": 16.0},
        ],
        "new_gap": False,
    }
    assert pages == {
        "direct": {"send": 110.0, "done": 131.0, "elapsed": 21.0},
        "callbacks": [3.0, 7.0, 12.0],
        "peak": 256.789,
    }
    assert all(
        type(v) is float for r in [*obs["pair"], pages["direct"]] for v in r.values()
    )
    assert all(type(t) is float for t in pages["callbacks"])
    row["pair"][0]["send"] = 2
    row["check"]["elapsed"] = 1
    row["callbacks"].clear()
    assert (obs, pages) == expected


@pytest.mark.parametrize(
    ("ticks", "expected"),
    [
        ([-100, 0, 4, 8, 12, 13, 75, 132], [4, 8, 12]),
        ([-1, 4, 12, 132], [4, 12]),
        ([-1, 3, 11, 14, 132], [3, 11, 14]),
        ([-1, 132], [-1, 132]),
        ([-1, 0, 20, 132], [0, 20]),
    ],
)
def test_minimal_closed_bracket_including_equal_boundaries(ticks, expected):
    _, pages = cards.project(_row(ticks))
    assert pages["callbacks"] == expected


@pytest.mark.parametrize("first_done", [3.5, 4.0])
def test_disjoint_or_touching_calls_return_unavailable(first_done):
    row = _row([-1, 0, 4, 8, 12, 70, 132])
    row["pair"][0].update(done=first_done, elapsed=first_done - 1)
    assert cards.project(row)[1]["callbacks"] is None


@pytest.mark.parametrize(
    ("ticks", "expected"),
    [
        ([-120, 0, 11, 70, 132], False),
        ([-200, -10, 11, 70, 132], False),
        ([-99.999, 0.001, 11, 70, 132], True),
        ([-99.998, 0.001, 11, 70, 132], False),
        ([-1, 0, 11, 70, 132, 232], True),
        ([-1, 0, 11, 70, 132, 231.999], False),
    ],
)
def test_new_gap_uses_end_time_and_complete_capture(ticks, expected):
    obs, _ = cards.project(_row(ticks))
    assert obs["new_gap"] is expected


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(probe="shared"),
        lambda r: r.update(recorded=True),
        lambda r: r["callbacks"].pop(),
        lambda r: r["callbacks"].__setitem__(0, 0),
        lambda r: r["callbacks"].__setitem__(2, 0),
        lambda r: r["callbacks"].__setitem__(2, float("nan")),
        lambda r: r["callbacks"].__setitem__(-1, 131),
        lambda r: r["callbacks"].__setitem__(-1, float("inf")),
        lambda r: r["pair"].reverse(),
        lambda r: r["pair"][0].update(send=True),
        lambda r: r["pair"][0].update(elapsed=11.002),
        lambda r: r["pair"][1].update(done=4),
        lambda r: r["check"].update(key="shared"),
        lambda r: r["check"].update(send=79, elapsed=52),
        lambda r: r.update(early=-1),
    ],
)
def test_bad_clocks_or_missing_coverage_stop_projection(change):
    row = _row([-1, 0, 4, 9, 70, 132])
    change(row)
    with pytest.raises(ValueError):
        cards.project(row)


def test_archive_card_projection_preserves_order_and_full_window_gap():
    rows = currency_overlap.read_record()["rows"]
    visible = cards.inputs()
    assert len(visible) == len(rows) == 36
    for r, (obs, pages) in zip(rows, visible, strict=True):
        assert set(obs) == {"pair", "new_gap"}
        assert set(pages) == {"direct", "callbacks", "peak"}
        for req, projected in zip(
            [*r["pair"], r["check"]], [*obs["pair"], pages["direct"]], strict=True
        ):
            assert projected == {k: req[k] for k in ("send", "done", "elapsed")}
        assert pages["peak"] == r["early"]
        assert obs["new_gap"] is any(
            b > 0 and b - a >= 100 for a, b in pairwise(r["callbacks"])
        )
        spans = [(c["send"], c["done"]) for c in obs["pair"]]
        full = longest_gap(spans, r["callbacks"], same_clock=True, complete=True)
        ticks = pages["callbacks"]
        if full is None:
            assert ticks is None
        else:
            assert longest_gap(spans, ticks, same_clock=True, complete=True) == full
            assert ticks[0] <= max(a for a, _ in spans) < ticks[1]
            assert ticks[-2] < min(b for _, b in spans) <= ticks[-1]


def test_separate_labels_and_development_markers_only():
    labels = cards.truth()
    assert len(labels) == 36
    assert all(set(r) == {"mode", "zone", "prior"} for r in labels)
    assert {i for i, r in enumerate(labels) if r["prior"]} == set(currency_recheck.ROWS)
    assert Counter((r["mode"], r["zone"]) for r in labels) == {
        (mode, zone): 3 for mode in "HRBQ" for zone in ("clean", "before", "after")
    }


def test_unfrozen_measurements_are_rejected(tmp_path, monkeypatch):
    path = tmp_path / "substitute.jsonl"
    path.write_bytes(b"{}")
    monkeypatch.setattr(currency_overlap, "SAMPLE", path)
    with pytest.raises(ValueError):
        cards.inputs()
