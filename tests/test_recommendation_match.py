"""Independent small assignment oracle and synthetic single-page contracts."""

import json
from itertools import product

import pytest

from triage import recommendation_match as match

MS = 1_000_000
BASE = 1_735_689_600 * 10**9
A, B, C = "AAAAAAAAAA", "BBBBBBBBBB", "CCCCCCCCCC"


def _oracle(front, rec, shift):
    # Work in the recommendation clock by moving the frontend interval.
    times = [t for t, _ in rec]
    requests = []
    for start, entry, end, sku in front:
        if start - shift * MS >= min(times) and end - shift * MS <= max(times):
            requests.append((entry - shift * MS, end - shift * MS, sku))
    direct = possible = complete = 0
    # -1 means unassigned. Reject repeated observations before considering
    # either semantic hypothesis. No matching or counting helper is reused.
    for assignment in product(range(-1, len(rec)), repeat=len(requests)):
        selected = [i for i in assignment if i != -1]
        if len(set(selected)) != len(selected):
            continue
        pairs = []
        for (entry, end, sku), i in zip(requests, assignment):
            if i != -1 and entry <= rec[i][0] <= end:
                pairs.append((sku, rec[i][1]))
        if len(pairs) != len(selected):
            continue
        if all(values == (sku,) for sku, values in pairs):
            direct = max(direct, len(pairs))
        if all(sku not in values for sku, values in pairs):
            possible = max(possible, len(pairs))
            if pairs and len(pairs) == len(requests):
                complete += 1
    return {
        "shift_ms": shift,
        "interior": len(requests),
        "as_input_max": direct,
        "as_output_max": possible,
        "complete_assignments": complete,
    }


def test_all_three_by_three_compatibility_graphs():
    skus = (A, B, C)
    front = [(BASE, BASE, BASE + 2 * MS, sku) for sku in skus]
    # Each output list forbids exactly the product pages whose IDs it contains.
    subsets = [
        tuple(s for s, bit in zip(skus, bits) if bit)
        for bits in product((0, 1), repeat=3)
    ]
    for values in product(subsets, repeat=3):
        rec = [(BASE + i * MS, ids) for i, ids in enumerate(values)]
        assert match.compare(front, rec, 0) == _oracle(front, rec, 0)


def test_shift_moves_coverage_and_candidates_at_closed_nanosecond_edges():
    rec = [(BASE, (A, B)), (BASE + MS, (C,)), (BASE + 2 * MS, ())]
    # A request must start inside the page even if handler entry is inside.
    # An observation before handler entry cannot be the recommendation call.
    front = [
        (BASE - 1, BASE, BASE + MS, A),
        (BASE, BASE, BASE + MS, A),
        (BASE, BASE + MS + 1, BASE + 2 * MS, B),
        (BASE + MS, BASE + MS, BASE + 2 * MS + 1, C),
    ]
    for shift in (-100, -1, 0, 1, 100):
        assert match.compare(front, rec, shift) == _oracle(front, rec, shift)
    assert match.compare(front, rec, 0)["complete_assignments"] == 1


def _triplet(req, sku, start=0):
    common = {
        "http.req.id": req,
        "http.req.method": "GET",
        "http.req.path": "/product/" + sku,
        "session": "shared",
    }
    rows = []
    for kind, offset in (
        ("request started", 0),
        ("serving product page", MS),
        ("request complete", 3 * MS - 1),
    ):
        stamp = f"2025-01-01T00:00:00.{start + offset:09}Z"
        rows.append({**common, "message": kind, "timestamp": stamp})
    rows[1]["id"] = sku
    rows[2].update({"http.resp.status": 200, "http.resp.took_ms": 2})
    return rows


def _page(rows):
    return "\n".join(map(json.dumps, rows))


def _list(stamp, *ids):
    row = {
        "name": "recommendationservice-server",
        "message": f"[Recv ListRecommendations] product_ids={list(ids)!r}",
    }
    # Keep decimal seconds literal; binary floats collapse adjacent nanoseconds.
    return '{"timestamp":' + stamp + "," + json.dumps(row)[1:]


def test_front_pairs_same_session_concurrency_only_within_one_page():
    a, b = _triplet("a", A), _triplet("b", B, 1)
    assert match._front(_page(a[:2])) == match._front(_page(a[2:])) == []
    rejected = _triplet("c", C)
    rejected[-1]["http.resp.status"] = 500
    rows = [a[0], b[0], a[1], b[1], a[2], b[2], *rejected]
    front = match._front("env platform is either empty or invalid\n" + _page(rows))
    assert front == [
        (BASE, BASE + MS, BASE + 3 * MS - 1, A),
        (BASE + 1, BASE + MS + 1, BASE + 3 * MS, B),
    ]
    rec = match._recommend(
        "\n".join(
            [
                _list("1735689600", C),
                _list("1735689600.001000000", B),
                _list("1735689600.002000001", A),
                _list("1735689600.003", A, B),
            ]
        )
    )
    assert match.compare(front, rec, 0) == _oracle(front, rec, 0)
    assert match.compare(front, rec, 0)["complete_assignments"] == 1


@pytest.mark.parametrize(
    "position,change",
    [
        (0, {"session": ""}),
        (1, {"session": "another"}),
        (2, {"http.req.method": "POST"}),
        (1, {"id": B}),
        (1, {"http.req.path": "/product/" + B}),
        (2, {"http.req.id": None}),
        (0, {"timestamp": "invalid"}),
        (1, {"timestamp": "2025-01-01T00:00:00.003Z"}),
        (2, {"http.resp.took_ms": 3}),
        (2, {"http.resp.took_ms": True}),
    ],
)
def test_bad_identity_or_timing_invalidates_the_page(position, change):
    rows = _triplet("a", A)
    rows[position].update(change)
    assert match._front(_page([*rows, *_triplet("b", B)])) == []


def test_no_duplicate_front_events_or_repeated_recommendation_observations():
    a = _triplet("a", A)
    assert match._front(_page([*a, a[-1]])) == []
    first = _list("1735689600.000000001", A)
    next_ns = _list("1735689600.000000002", A)
    assert match._recommend(first + "\n" + next_ns) == [
        (BASE + 1, (A,)),
        (BASE + 2, (A,)),
    ]
    assert match._recommend(first + "\n" + first) == []
    assert match._recommend(next_ns + "\n" + first) == []


def test_untrimmed_identifiers_are_not_valid_even_when_all_three_lines_agree():
    assert match._front(_page(_triplet(" padded", A))) == []
    padded = [row | {"session": "padded "} for row in _triplet("req", B)]
    assert match._front(_page(padded)) == []


def test_empty_and_five_item_outputs_are_both_valid_at_the_same_clock_tick():
    ids = (A, B, C, "D" * 10, "E" * 10)
    body = _list("1735689600") + "\n" + _list("1735689600", *ids)
    assert match._recommend(body) == [(BASE, ()), (BASE, ids)]


@pytest.mark.parametrize(
    "bad",
    [
        _list("0", A),
        _list("4294967296", A),
        _list("true", A),
        _list('"123"', A),
        _list("1735689600.0000000001", A),
        _list("2", A, A),
        _list("2", "short"),
        _list("2", A, B, C, "D" * 10, "E" * 10, "F" * 10),
        _list("2", A).replace("recommendationservice-server", "another-server"),
        _list("2", A).replace("product_ids", "unknown"),
    ],
)
def test_an_invalid_recommendation_cannot_leave_a_plausible_subset(bad):
    assert match._recommend(_list("1", A) + "\n" + bad) == []


def test_abstain_on_sparse_or_too_dense_pages_without_guessing_a_count():
    front = [(BASE, BASE, BASE + 12, A)] * 13
    rec = [(BASE + i, (B, C)) for i in range(13)]
    empty = match.compare(front, [], 0)
    assert empty["interior"] == empty["complete_assignments"] == 0
    assert match.counterexample(front, []) is None
    assert match.counterexample(front, rec[:1]) is None
    dense = match.compare(front, rec, 0)
    assert dense["as_output_max"] == 13 and dense["complete_assignments"] is None
    assert match.counterexample(front, rec) is None
