"""Private clock sensitivity, isolated from reviewer inputs. Synthetic records only."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest
from test_failure_timing import ok
from test_frontend_failures import SECRET, text, trace

from scripts import monitor_alignment as cli
from triage import monitor_alignment, remediate, sample_match
from triage.kube import KubeResult
from triage.reviewer import packet
from triage.symptom_scope import MARKER
from triage.trajectory import review

START = "2026-01-01T00:00:00Z"
LATE = "2026-01-01T00:02:45.500000001Z"
EARLY = "2025-12-31T23:59:59.999999999Z"


def order(i, second=55, **changes):
    return ok(i, ms=201, timestamp=f"2026-01-01T00:00:{second:02d}Z", **changes)


def example(*pages, observed=None):
    body = text([order(1), order(2), order(3)] if observed is None else observed)
    lc = SimpleNamespace(_run=lambda *_: KubeResult(True, body))
    before = remediate.observe(lc, START, min_seconds=0, max_seconds=0)
    before.update(seconds=165, seconds_basis="since")
    record = trace(*pages)
    record.update(before=before, frame="prod", prompt_version="v4")
    record["messages"].insert(
        0, {"role": "user", "content": MARKER + remediate.describe(before, checkout=True)}
    )
    return record


@pytest.mark.parametrize(
    ("times", "current", "historical"),
    [([10, 300], 155, 300), ([199, 202], 200.5, 202), ([12, 99.5, 204], 99.5, 100)],
)
def test_median_matches_the_recorded_summary_version(times, current, historical):
    orders = [ok(i, ms=ms) for i, ms in enumerate(reversed(times))]
    raw = example(orders, observed=orders)
    assert raw["before"]["checkout_p50_ms"] == current
    for legacy, expected in ((False, current), (True, historical)):
        if legacy:
            before = raw["before"]
            del before["summary_revision"], before["traffic_scope"], before["observation_revision"]
            del before["seconds_basis"]
            before["checkout_p50_ms"] = historical
            raw["messages"][0]["content"] = MARKER + remediate.describe(before, checkout=True)
        result = monitor_alignment.analyze(raw)
        assert result["monitor"]["order_upper_median_ms"] == expected
        for group in ("nominal", "visible"):
            summary = result[group]
            assert summary["order_upper_median_ms"] == expected
            assert summary["order_median_agrees"] and summary["order_counts_agree"]


def test_matching_only_the_upper_value_does_not_verify_a_modern_pair():
    raw = example([ok(1, ms=10), ok(2, ms=155)], observed=[ok(1, ms=10), ok(2, ms=300)])
    nominal = monitor_alignment.analyze(raw)["nominal"]
    assert nominal["order_upper_median_ms"] == 82.5
    assert not nominal["order_median_agrees"] and not nominal["order_counts_agree"]


def test_aligned_median_and_acknowledged_residuals_keep_time_out_of_reviewer():
    raw = example(
        [ok(4, timestamp=EARLY, ms=201), ok(5, timestamp=LATE, ms=201)],
        [order(1), order(2), order(3)],
        [order(1)],
    )
    raw["tool_calls"].reverse()
    before = copy.deepcopy(raw)
    row = monitor_alignment.analyze(raw)
    assert before == raw
    assert row["visible"]["seen"] == 5 and row["visible"]["unmatched_min"] == 2
    assert row["nominal"]["order_counts_agree"] and row["nominal"]["slow_orders"] == 3
    assert row["nominal"]["first_order_turn"] == 3
    assert [p["call"] for p in row["calls"]] == [3, 2]
    assert row["calls"][0]["earlier_orders"] == row["calls"][0]["later_orders"] == 1
    assert row["sensitivity"][0]["outside_or_excess_min"] == 2
    assert row["sensitivity"][1]["orders"]["boundary"] == 2
    # With a wider hypothetical window all five become possible, but three
    # orders is still a hard maximum. No double counting of the two excesses.
    assert row["sensitivity"][1]["possible_unmatched_min"] == 2
    assert row["sensitivity"][1]["outside_or_excess_min"] == 2
    assert row["sensitivity"][1]["interior_unmatched_min"] == 0
    raw["before"]["since"] = "2026-01-01T00:10:00Z"
    assert not monitor_alignment.analyze(raw)["nominal"]["seen"]
    assert packet(review(before), "a" * 32) == packet(review(raw), "a" * 32)
    for marker in ("2026-", "2025-", SECRET, "frontend-abc", "request complete"):
        assert marker not in json.dumps(row)


def test_same_21st_century_second_boundary_is_inclusive_and_old_ids_never_revive():
    raw = example(
        [ok(1, timestamp=START), ok(2, timestamp="2026-01-01T00:02:45Z"), order(3)],
        [order(3, second=56)],
        [order(3)],
    )
    row = monitor_alignment.analyze(raw)
    assert row["visible"]["orders"] == row["nominal"]["orders"] == 2
    assert not row["nominal"]["order_counts_agree"]
    assert row["sensitivity"][0]["orders"]["interior"] == 1
    assert row["sensitivity"][1]["orders"]["interior"] == 0


def test_identical_window_counts_can_lack_request_identity():
    raw = example([order(11), order(12), order(13)])
    # Every timing and count agrees, though none of these are the monitored requests.
    assert monitor_alignment.analyze(raw)["nominal"]["order_counts_agree"]
    body = text([order(1), order(2), order(3)])
    rows = remediate._window(body)[0]
    snapshot = sample_match.Sample(raw["before"], rows, body)
    assert sample_match.inspect(raw, snapshot)["absent"] == 3


def test_nominal_membership_not_enough_for_matching_aggregate_or_claiming_all_orders():
    raw = example([order(1), order(2), ok(3, ms=900)])
    row = monitor_alignment.analyze(raw)
    assert row["nominal"]["order_median_agrees"] and not row["nominal"]["order_counts_agree"]
    assert row["nominal"]["unmatched_min"] == 1
    early = example([ok(i, timestamp=EARLY, ms=201) for i in (1, 2, 3)])
    report = monitor_alignment.analyze(early)
    assert not report["nominal"]["orders"] and report["visible"]["order_counts_agree"]


@pytest.mark.parametrize(
    "delta",
    [
        {"since": None},
        {"since": "2026-01-01T00:01:01.1Z"},
        {"since": "2026-03-32T00:00:00Z"},
        {"seconds": 120},
        {"seconds": 165.0},
        {"seconds": True},
        {"checkout_p50_ms": 999},
        {"requests": 99},
        {"checkout_failed": 1},
        {"card_rejected": True},
        {"observation_error": "failed"},
        {"summary_revision": "future"},
        {"observation_revision": "future"},
        {"traffic_scope": "future"},
    ],
)
def test_reject_ambiguous_or_non_delayed_branch_and_changed_measurement(delta):
    raw = example([order(1)])
    raw["before"].update(delta)
    assert monitor_alignment.analyze(raw) == {"state": "abstain"}


@pytest.mark.parametrize(
    "change",
    [{"record_only": True}, {"error": "x"}, {"observed": {}}, {"prompt_version": "v3"}, {"frame": "other"}],
)
def test_abstains_outside_trusted_legacy_pilot(change):
    raw = example([order(1)])
    assert monitor_alignment.analyze({**raw, **change}) == {"state": "abstain"}


def test_cli_single_run_has_no_private_strings_and_refuses_overwrite_or_incomplete_batch(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(cli, "DEFAULT", tmp_path)
    path = tmp_path / "FL10-r2.json"
    raw = example([order(1), order(2)], ["no logs"])
    path.write_text(json.dumps(raw), encoding="utf8")
    out = tmp_path / "out"
    assert cli.main(["--run", "FL10-r2", "--out", str(out)]) == 0
    note = (out / "report.md").read_text(encoding="utf8")
    assert "仅见部分下单" in note and "早于估算窗" in note
    report = json.loads((out / "summary.json").read_bytes())
    assert report["runs"] == 1 and report["summary"]["nominal"]["orders"] == 1
    assert len(report["sweep"]) == 5
    for marker in (SECRET, START, "frontend-abc", "request complete"):
        assert marker not in note + json.dumps(report)
    for args in (
        ["--run", "FL10-r2", "--out", str(out)],
        ["--out", str(tmp_path / "other")],
        ["--run", "OTHER", "--out", str(out)],
    ):
        with pytest.raises(SystemExit) as exc:
            cli.main(args)
        assert exc.value.code == 2
    assert not (tmp_path / "other").exists()
    assert (out / "report.md").read_text(encoding="utf8") == note
