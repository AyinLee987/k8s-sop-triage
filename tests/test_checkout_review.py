"""Exact discrete oracle for nested gRPC spans and missing local markers."""

from itertools import product

import pytest

from experiments.business import checkout_review as lab
from triage.checkout_bounds import GapBounds, from_nested_spans, review_duration

SDK = {
    "client_gap_ns": 2,
    "conversion_rpc_ns": 3,
    "conversion_server_ns": 2,
    "charge_rpc_ns": 4,
    "charge_server_ns": 2,
}


def test_all_partial_observations_match_the_attainable_business_intervals():
    possible = []
    for tail, lead, after, before in product(range(3), repeat=4):
        if after + before > 2:
            continue
        # Vary conversion return and charge dispatch within the RPC slack.
        for left, right in product(range(2), range(3)):
            possible.append(((tail, lead, after, before), tail + left + 2 + right + lead, 2 - after - before))
    for subset in product((0, 1, 2, None), repeat=4):
        compatible = [
            (outer, inner)
            for margins, outer, inner in possible
            if all(s is None or s == m for s, m in zip(subset, margins, strict=True))
        ]
        kwargs = {**SDK, **dict(zip(lab._FIELDS, subset, strict=True))}
        if not compatible:
            with pytest.raises(ValueError):
                from_nested_spans(**kwargs)
            continue
        data = from_nested_spans(**kwargs)
        for i, bounds in enumerate((data.conversion_to_charge, data.between_clients)):
            actual = {pair[i] for pair in compatible}
            assert actual == set(range(bounds.lower_ns, bounds.upper_ns + 1))
            for cutoff in range(11):
                reached = {n >= cutoff for n in actual}
                for claim in (False, True):
                    want = "hold" if len(reached) > 1 else "keep" if claim in reached else "correct"
                    assert review_duration(bounds, claimed_at_least=claim, cutoff_ns=cutoff) == want


@pytest.mark.parametrize("field", [*SDK, *lab._FIELDS])
@pytest.mark.parametrize("bad", [False, -1, 1.2, [], {}, "2"])
def test_invalid_offsets_and_durations_are_not_evidence(field, bad):
    with pytest.raises(ValueError):
        from_nested_spans(**{**SDK, field: bad})


@pytest.mark.parametrize("field", SDK)
def test_enclosing_spans_are_required(field):
    with pytest.raises(ValueError):
        from_nested_spans(**{**SDK, field: None})


@pytest.mark.parametrize("field", lab._FIELDS)
def test_reject_offsets_larger_than_enclosing_span(field):
    with pytest.raises(ValueError):
        from_nested_spans(**{**SDK, field: 3})


@pytest.mark.parametrize("value", [0, 1, None, [], {}, "false"])
def test_require_literal_threshold_claims(value):
    with pytest.raises(ValueError):
        review_duration(GapBounds(0, 3), claimed_at_least=value, cutoff_ns=1)


def _row(a, b, c, d):
    # Same spans in all variants. Only the application marker positions differ.
    return [x * 1_000_000 for x in [0, 0, a, b, c, d, 150, 150, 150, 0, 0, 50, 50, 100, 100, 150, 150]]


def test_held_markers_cannot_influence_the_decision():
    short = _row(50, 100, 100, 100)
    long = _row(0, 50, 100, 150)
    assert lab.review(short, "sdk") == lab.review(long, "sdk") == ((True, "keep"), (True, "hold"))
    assert lab.review(short, "receivers") == lab.review(long, "receivers")
    assert lab.review(short, "clients")[1] == (True, "correct")
    assert lab.review(long, "clients")[1] == (True, "keep")
    assert lab.score([short] * 25)["both"]["wrong_correct"] == 25
    assert lab.score([long] * 25)["both"]["right_keep"] == 50


def test_missing_receiver_events_do_not_leak_through_the_scoring_clock():
    early = [0, 0, 0, 50, 50, 50, 50, 50, 50, 0, 0, 50, 50, 50, 50, 50, 50]
    late = early.copy()
    late[2] = 50
    first, second = ([v * 1_000_000 for v in r] for r in (early, late))
    assert lab.review(first, "clients") == lab.review(second, "clients") == ((False, "hold"), (False, "keep"))
    assert lab.review(first, "receivers")[0] == (False, "correct")
    assert lab.review(second, "receivers")[0] == (False, "keep")


def test_a_panel_must_be_complete_and_reproducible(tmp_path, capsys):
    with pytest.raises(ValueError):
        lab.score([])
    with pytest.raises(SystemExit) as err:
        lab.main(["--source", str(tmp_path)])
    assert err.value.code == 2
    out = capsys.readouterr()
    assert not out.out and str(tmp_path) not in out.err
