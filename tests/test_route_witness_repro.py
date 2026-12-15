"""Offline controls for the synthetic two-poll experiment. Never open the historical cohort."""

import json
import sys
from pathlib import Path

import pytest

from scripts import route_witness_repro as experiment
from triage import (
    observation_stats,
    remediate,
    route_prompt,
    route_snapshot,
    symptom_scope,
    traffic_scope,
)


@pytest.fixture(autouse=True)
def cohort(monkeypatch):
    inputs = {}

    def sources(root):
        assert root == experiment.DEFAULT
        return list(inputs)

    monkeypatch.setattr(experiment, "sources", sources)
    monkeypatch.setattr(experiment.holmes_io, "read_response", inputs.__getitem__)
    return inputs


def _summary(orders=7, slow=3, median=20):
    return remediate.describe(
        {
            "seconds": 166,
            "requests": 100,
            "slow_180ms": slow,
            "share_slow": slow / 100,
            "p50_ms": 20,
            "p90_ms": 200 if slow >= 10 else 20,
            "p99_ms": 200 if slow else 20,
            "checkout_attempts": orders,
            "checkout_p50_ms": median if orders else None,
            "http_500": 2,
            "checkout_failed": int(bool(orders)),
            "card_rejected": int(bool(orders)),
        },
        checkout=True,
    )


def _source(line):
    return {
        "messages": [
            {
                "role": "user",
                "content": "private example\n" + symptom_scope.MARKER + line + "\nprivate instructions",
            },
            {"role": "assistant", "content": "private answer"},
            {"role": "user", "content": symptom_scope.MARKER + _summary(slow=0)},
        ],
        "before": {"requests": 999, "since": "private date"},
        "result": "private result",
    }


@pytest.mark.parametrize(
    "options,limits,flip,all_or_none",
    [
        ({}, (0, 3), True, True),
        ({"slow": 5, "median": 200}, (4, 5), True, False),
        ({"slow": 15}, (0, 3), False, False),
        ({"slow": 0}, (0, 0), False, False),
        ({"orders": 2, "median": 20.5}, (0, 0), False, False),
        ({"orders": 0}, (0, 0), False, False),
    ],
)
def test_real_capture_and_public_rendering_preserve_every_value(
    options, limits, flip, all_or_none, monkeypatch
):
    seen = []
    capture = route_snapshot.capture

    def check(stats, rows, body):
        assert len(rows) == 100
        assert all(
            row.end_ns and row.method == ("POST" if row.path == remediate.CHECKOUT else "GET") for row in rows
        )
        seen.append(stats["requests"])
        return capture(stats, rows, body)

    monkeypatch.setattr(route_snapshot, "capture", check)
    original = _summary(**options)
    row, pair = experiment._compare(original)
    assert seen == [100, 100]
    assert row["same_summary"] and row["only_checkout_flip"] is flip
    assert row["none_to_all"] is all_or_none
    assert row["distinguished"] is (limits[0] != limits[1])
    assert len({remediate.describe(stats, checkout=True) for stats, _ in pair}) == 1
    for side, (stats, snapshot), count in zip(experiment.SIDES, pair, limits, strict=True):
        assert observation_stats.current(stats, traffic_scope.SINCE)
        assert stats["seconds"] == 166 and not stats["legacy_card_rejected"]
        assert route_snapshot.validate(stats, snapshot)
        assert row[side]["slow_orders"] == count == snapshot["routes"]["POST /cart/checkout"]["ge180"]
        assert row[side]["routes"] == {k: v for k, v in snapshot["routes"].items() if v["n"]}
        assert sum(bucket["count"] for bucket in row[side]["buckets"]) == 100
        legacy = {k: v for k, v in stats.items() if k not in ("seconds_basis", "summary_revision")}
        assert remediate.describe(legacy, checkout=True) == original


def test_only_initial_visible_line_is_constrained_and_unsupported_rows_abstain(cohort):
    cohort[Path("pair.json")] = _source(_summary())
    cohort[Path("control.json")] = _source(_summary(slow=0))
    cohort[Path("odd.json")] = _source(_summary(orders=3, median=20.5))
    cohort[Path("missing.json")] = _source(_summary(median=None))
    cohort[Path("twice.json")] = _source(_summary() + "\n" + symptom_scope.MARKER + _summary())
    result = experiment.reproduce()
    assert result["summary"] == {
        "runs": 5,
        "pairs": 2,
        "same_summary": 2,
        "different_tables": 2,
        "distinguished": 1,
        "only_checkout_flip": 1,
        "none_to_all": 1,
        "abstentions": {
            "no_integer_ms_witness": 1,
            "undisplayed_checkout_median": 1,
            "missing_unique_initial_measurement": 1,
        },
    }
    assert result["records"]["pair"]["requests"] == 100
    assert not result["records"]["control"]["only_checkout_flip"]
    assert [label for label, _, _ in experiment.pairs()] == ["pair", "control"]
    payload = json.dumps(result, allow_nan=False)
    assert all(s not in payload for s in ("private", "visitor-", "synthetic-", "timestamp", "session", "since"))


def test_unavailable_capture_never_counts_as_a_zero(cohort, monkeypatch):
    cohort[Path("example.json")] = _source(_summary())
    monkeypatch.setattr(route_snapshot, "capture", lambda *_: None)
    assert experiment.reproduce()["summary"]["abstentions"] == {"no_verified_snapshot": 1}
    assert not list(experiment.pairs())


def test_nearby_percentage_is_not_an_exact_reproduction(cohort):
    cohort[Path("rounded.json")] = _source(_summary().replace("占 3.0%", "占 3.1%"))
    assert experiment.reproduce()["summary"]["abstentions"] == {"displayed_values_differ": 1}


def test_changed_visible_column_cannot_count_as_a_success(cohort, monkeypatch):
    cohort[Path("example.json")] = _source(_summary())
    section = route_prompt.section

    def corrupt(stats, snapshot):
        lines = section(stats, snapshot).splitlines()
        i = next(i for i, line in enumerate(lines) if line.startswith("POST /cart/checkout | "))
        route, values = lines[i].split(" | ")
        fields = values.split()
        fields[route_snapshot.FIELDS.index("ge180")] = "99"
        lines[i] = route + " | " + " ".join(fields)
        return "\n".join(lines)

    monkeypatch.setattr(route_prompt, "section", corrupt)
    assert experiment.reproduce()["records"]["example"] == {"abstain": "wrong_checkout_column"}


def test_cli_exports_only_aggregate_witnesses_and_refuses_an_existing_file(cohort, monkeypatch, tmp_path):
    cohort[Path("example.json")] = _source(_summary())
    output = tmp_path / "result.json"
    monkeypatch.setattr(sys, "argv", ["experiment", "--out", str(output)])
    experiment.main()
    saved = output.read_bytes()
    assert json.loads(saved) == experiment.reproduce()
    with pytest.raises(SystemExit):
        experiment.main()
    assert output.read_bytes() == saved
