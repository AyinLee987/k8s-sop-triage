"""End-to-end checks of paired claim replay using only synthetic monitor summaries."""

import json
import sys

import pytest
from test_route_witness_repro import _summary

from scripts import route_claim_repro as replay


@pytest.fixture(autouse=True)
def trials(monkeypatch):
    rows = []
    monkeypatch.setattr(replay.witnesses, "_trials", lambda: iter(rows))
    return rows


@pytest.mark.parametrize(
    "options, flip, constant, exceptions",
    [
        ({}, "only_checkout", "all_checkout_slow", 3),
        ({"orders": 3, "slow": 10, "median": 200}, "all_checkout_slow", "only_checkout", 1),
    ],
)
def test_both_directions_and_side_order(trials, options, flip, constant, exceptions):
    row, pair = replay.witnesses._compare(_summary(**options))
    trials.append(("pair", row, pair))
    result = replay.reproduce()
    assert result["synthetic"] and result["pairs"] == 1 and not result["abstentions"]
    counts = result["summary"]
    assert counts[flip + "_ge"] == {
        "refuted": 1,
        "supported": 1,
        "drafts": 1,
        "opposite_pairs": 1,
        "switched_correctly": 1,
        "only_false_side_edited": 1,
        "unresolved_nonempty": 0,
        "newly_resolved": 2,
        "resolved_from_summary": 0,
    }
    assert counts[constant + "_ge"]["resolved_from_summary"] == 2
    assert counts[constant + "_ge"]["newly_resolved"] == 0
    assert counts[constant + "_ge"]["refuted"] == 2
    assert counts[flip + "_gt"]["switched_correctly"] == 1
    assert "resolved_from_summary" not in counts[flip + "_gt"]
    original = result["results"]["pair"]
    assert [(s["truth"], s["exceptions"], s["draft"]) for s in original[flip + "_ge"]] == [
        ("no", exceptions, True),
        ("yes", 0, False),
    ]
    swapped = {**row, "minimum": row["maximum"], "maximum": row["minimum"]}
    trials[0] = ("pair", swapped, pair[::-1])
    other = replay.reproduce()
    assert other["summary"] == counts
    assert other["results"]["pair"] == {key: arms[::-1] for key, arms in original.items()}


@pytest.mark.parametrize(
    "options, kind", [({"slow": 0}, "only_checkout"), ({"orders": 0}, "all_checkout_slow")]
)
def test_empty_denominator_and_skipped_pair_are_distinct(trials, options, kind):
    trials.append(("skip", {"abstain": "no_verified_snapshot"}, None))
    trials.append(("control", *replay.witnesses._compare(_summary(**options))))
    result = replay.reproduce()
    assert result["pairs"] == 1 and result["abstentions"] == {"no_verified_snapshot": 1}
    assert set(result["results"]) == {"control"}
    for suffix in ("_ge", "_gt"):
        counts = result["summary"][kind + suffix]
        assert counts["empty"] == 2
        assert counts["drafts"] == counts["unresolved_nonempty"] == 0
        for side in result["results"]["control"][kind + suffix]:
            assert side["total"] == side["exceptions"] == 0
            assert side["truth"] == side["with_table"] == "unknown"
            assert not side["draft"]


def test_bucket_oracle_keeps_exact_boundary_out_of_strict_claims():
    buckets = [
        {"ms": 180, "checkout": True, "count": 2},
        {"ms": 181, "checkout": True, "count": 1},
        {"ms": 180, "checkout": False, "count": 3},
    ]
    assert replay._oracle(buckets, "only_checkout", "≥") == (6, 6, 3, "no")
    assert replay._oracle(buckets, "only_checkout", ">") == (6, 1, 1, "yes")
    assert replay._oracle(buckets, "all_checkout_slow", "≥") == (6, 3, 3, "yes")
    assert replay._oracle(buckets, "all_checkout_slow", ">") == (6, 3, 1, "no")


@pytest.mark.parametrize(
    "change, message",
    [
        ("summary", "ordinary pilot inputs differ"),
        ("table", "reported interval excludes generated data"),
        ("draft", "unexpected edit"),
    ],
)
def test_mismatched_evidence_or_edit_never_writes_result(trials, monkeypatch, tmp_path, change, message):
    row, pair = replay.witnesses._compare(_summary())
    if change == "summary":
        pair[0][0]["seconds"] += 1
    elif change == "table":
        pair = pair[::-1]  # swapping only the observed tables breaks the independent bucket oracle
    else:
        preview = replay.wording.preview

        def corrupt(*args, **kwargs):
            draft = preview(*args, **kwargs)
            if draft:
                draft["fields"][0]["after"] = "1000"
            return draft

        monkeypatch.setattr(replay.wording, "preview", corrupt)
    trials.append(("pair", row, pair))
    out = tmp_path / "claims.json"
    monkeypatch.setattr(sys, "argv", ["experiment", "--out", str(out)])
    with pytest.raises(ValueError, match=message):
        replay.main()
    assert not out.exists()


def test_cli_exports_counts_without_transcripts_and_keeps_existing_file(trials, monkeypatch, tmp_path):
    trials.append(("pair", *replay.witnesses._compare(_summary())))
    out = tmp_path / "claims.json"
    monkeypatch.setattr(sys, "argv", ["experiment", "--out", str(out)])
    replay.main()
    saved = out.read_bytes()
    assert json.loads(saved) == replay.reproduce()
    assert b"frontend-synthetic" not in saved and b"root_causes" not in saved
    with pytest.raises(SystemExit):
        replay.main()
    assert out.read_bytes() == saved
