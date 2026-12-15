"""Exercise the real monitor callback against in-memory frontend output."""

import json
from copy import deepcopy
from dataclasses import replace
from itertools import combinations_with_replacement
from math import inf, nextafter
from types import SimpleNamespace

import pytest

from triage import remediate
from triage import route_snapshot as snap
from triage.kube import KubeResult


def done(i, route="GET /", ms=1, status=200, session="private-visitor"):
    method, path = route.split(" ")
    return {
        "message": "request complete",
        "http.req.id": f"private-{i}",
        "session": session,
        "http.req.method": method,
        "http.req.path": path,
        "http.resp.status": status,
        "http.resp.took_ms": ms,
        "timestamp": "2026-01-01T00:00:03.123456789Z",
    }


def poll(*events):
    text = "\n".join(json.dumps(e) for e in events)
    calls, samples = [], []

    def run(args, timeout):
        calls.append(args)
        return KubeResult(True, text)

    stats = remediate.observe(
        SimpleNamespace(_run=run),
        "2026-01-01T00:00:00Z",
        min_seconds=0,
        max_seconds=0,
        on_sample=lambda *args: samples.append(args),
    )
    assert len(calls) == len(samples) == 1 and stats == samples[0][0]
    return samples[0]


def test_only_user_completions_once_per_id_and_no_dynamic_labels():
    sample = poll(
        done(1),
        done(1),
        {"message": "request started"},
        done(2, "GET /product/0PUK6V6EV0", 100),
        done(3, "GET /cart", 180, 500),
        done(4, "POST /cart", 100.01, 302),
        done(5, "POST /cart", 1000, 503),
        done(6, "POST /cart/checkout", 179.99, 204),
        done(7, "POST /cart/checkout", 180, 302),
        done(8, "POST /cart/checkout", 0, 401),
        done(9, "POST /cart/checkout", 999.9, 500),
        done(10, "POST /setCurrency", "100.0", 302),
        done(11, "GET /product/private", 1001, 404),
        done(12, "GET /cart?private", 0),
        done(13, "GET /_healthz", 1000, 500),
        *(
            done(14, session=s)
            for s in (
                *remediate.AMBIENT_SESSIONS,
                "x-liveness-probe",
                "x-readiness-probe",
                "b05e0001-private",
            )
        ),
    )
    saved = deepcopy(sample)
    result = snap.capture(*sample)
    assert saved == sample
    assert snap.validate(sample[0], json.loads(json.dumps(result, sort_keys=True)))
    assert tuple(result["routes"]) == snap.ROUTES
    assert all(tuple(row) == snap.FIELDS for row in result["routes"].values())
    assert {k: list(row.values()) for k, row in result["routes"].items()} == {
        "GET /": [1, 1, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0],
        "GET /product/*": [1, 100, 100, 1, 0, 0, 0, 1, 0, 0, 0, 0],
        "GET /cart": [1, 180, 180, 0, 1, 1, 0, 0, 0, 0, 1, 1],
        "POST /cart": [2, 100.01, 1000, 0, 2, 1, 1, 0, 1, 0, 1, 1],
        "POST /cart/checkout": [4, 0, 999.9, 0, 3, 2, 0, 1, 1, 1, 1, 1],
        "POST /setCurrency": [1, 100, 100, 1, 0, 0, 0, 0, 1, 0, 0, 0],
        "other": [2, 0, 1001, 0, 1, 1, 1, 1, 0, 1, 0, 0],
    }
    encoded = json.dumps(result)
    assert not any(s in encoded for s in ("private", "0PUK6V6EV0", "2026", "http.req", "timestamp"))


def test_float_thresholds_use_monitor_values_without_rounding():
    times = (0, 1, 1.1, 2, 99, 99.99, 100, "100.1", 101, 179.99, 180, 999, 999.9, 1000, 1001)
    stats, rows, body = poll(*(done(i, ms=m) for i, m in enumerate(times)))
    counts = snap.capture(stats, tuple(reversed(rows)), body)["routes"]["GET /"]
    assert list(counts.values()) == [15, 0, 1001, 1, 8, 5, 2, 15, 0, 0, 0, 0]
    assert all(type(n) is int for n in counts.values())


def test_same_bins_and_global_quantiles_do_not_prove_a_constant_duration():
    # Same two requests by route, status and threshold. Only the range differs.
    left = poll(done(1, ms=37.5), done(2, ms=37.5))
    right = poll(done(1, ms=12.125), done(2, ms=37.5))
    assert left[0] == right[0]
    a, b = (snap.capture(*sample)["routes"]["GET /"] for sample in (left, right))
    assert a["min_ms"] == a["max_ms"] == b["max_ms"] == 37.5
    assert b["min_ms"] == 12.125
    assert {**b, "min_ms": 37.5} == a


def test_slow_5xx_can_switch_routes_with_all_other_counts_unchanged():
    def make(get_error, post_error):
        return poll(
            done(1, "GET /cart", get_error, 500),
            done(2, "GET /cart", post_error, 200),
            done(3, "POST /cart", post_error, 503),
            done(4, "POST /cart", get_error, 302),
        )

    left, right = make(180, 179.9), make(179.9, 180)
    assert left[0] == right[0] and left[0]["slow_non_error"] == 1
    a, b = snap.capture(*left), snap.capture(*right)
    for projected, expected in ((a, [1, 0]), (b, [0, 1])):
        assert [projected["routes"][key]["ge180_5xx"] for key in ("GET /cart", "POST /cart")] == expected
    # Changing just one route would make the aggregate slow success count impossible.
    a["routes"]["GET /cart"]["ge180_5xx"] = 0
    assert not snap.validate(left[0], a)
    a["routes"]["POST /cart"]["ge180_5xx"] = 1
    assert a == b and snap.validate(left[0], a)


@pytest.mark.parametrize(
    ("ms", "code", "bad"), [(180, 500, 0), (179, 503, 1), (200, 404, 1), (190, 500, True)]
)
def test_slow_5xx_must_fit_both_marginals(ms, code, bad):
    sample = poll(done(1, "GET /cart", ms, code))
    view = snap.capture(*sample)
    view["routes"]["GET /cart"]["ge180_5xx"] = bad
    assert not snap.validate(sample[0], view)


@pytest.mark.parametrize(
    ("a", "b", "global_median", "order_median"),
    [
        (((1, 50, 99), (80,)), ((1, 80, 99), (10,)), 80, 50),
        (((1, 40, 60, 99), (10,)), ((1, 40, 60, 99), (80,)), 40, 50),
        # Middle sum 50, minimum 10: the larger middle order cannot reach 80.
        (((10, 20, 30, 99), (80, 80)), ((10, 20, 30, 99), (1, 80)), 80, 25),
        # Middle sum 150, maximum 99: the smaller middle order must exceed 25.
        (((1, 70, 80, 99), (10, 20, 25)), ((1, 70, 80, 99), (10, 20, 90)), 25, 75),
    ],
)
def test_checkout_median_constrains_the_overall_rank(a, b, global_median, order_median):
    def sample(orders, cart):
        return poll(
            *(done(f"view-{i}", "GET /cart", ms) for i, ms in enumerate(cart)),
            *(done(i, "POST /cart/checkout", ms) for i, ms in enumerate(orders)),
        )

    left, right = sample(*a), sample(*b)
    original, mixed = snap.capture(*left), snap.capture(*right)
    assert original["routes"]["POST /cart/checkout"] == mixed["routes"]["POST /cart/checkout"]
    assert left[0]["p50_ms"] == global_median and left[0]["checkout_p50_ms"] == order_median
    assert not snap.validate(left[0], mixed)


@pytest.mark.parametrize(
    "lo,hi",
    [
        (0.0, nextafter(0, inf)),
        (nextafter(0, inf), 2 * nextafter(0, inf)),
        (0.1, 0.2),
        (100, nextafter(100, inf)),
        (nextafter(180, 0), 180),
        (1, 2**54),
        (1000, nextafter(2**63, 0)),
    ],
)
def test_rounded_even_median_never_eliminates_the_true_pair(lo, hi):
    sample = poll(*(done(i, "POST /cart/checkout", ms) for i, ms in enumerate((lo, lo, hi, hi))))
    assert snap.capture(*sample) is not None


def test_empty_single_and_noninteger_endpoint_validation():
    sample = poll(done(1, ms=0.5))
    stats = sample[0]
    view = snap.capture(*sample)
    assert view["routes"]["other"]["min_ms"] is view["routes"]["other"]["max_ms"] is None
    for field in ("min_ms", "max_ms"):
        for value in (None, False, "0.5", -1, float("nan"), inf, 2**63, 0.25, 0.75):
            bad = deepcopy(view)
            bad["routes"]["GET /"][field] = value
            assert not snap.validate(stats, bad)
        bad = deepcopy(view)
        bad["routes"]["other"][field] = 0
        assert not snap.validate(stats, bad)


@pytest.mark.parametrize("edge", [100, 180, 1000])
def test_one_ulp_stride_constrains_the_threshold_bins_even_when_rounding_hides_it(edge):
    sample = poll(done(1, ms=nextafter(edge, 0)), done(2, ms=edge), done(3, ms=nextafter(edge, inf)))
    snapshot = snap.capture(*sample)
    row = snapshot["routes"]["GET /"]
    assert row["min_ms"] < edge < row["max_ms"]
    assert sample[0]["p50_ms"] == sample[0]["p99_ms"] == edge
    row["min_ms"] = edge
    assert not snap.validate(sample[0], snapshot)


def test_two_orders_require_their_actual_endpoint_mean():
    sample = poll(done(1, "POST /cart/checkout", 100), done(2, "POST /cart/checkout", 200))
    view = snap.capture(*sample)
    assert sample[0]["checkout_p50_ms"] == 150
    assert not snap.validate({**sample[0], "checkout_p50_ms": 149}, view)
    view["routes"]["POST /cart/checkout"]["max_ms"] = 201
    assert not snap.validate(sample[0], view)


def test_exact_large_integers_roundtrip_but_adjacent_values_cannot_collapse():
    sample = poll(done(1, ms=2**53), done(2, ms=2**53 + 2))
    row = snap.capture(*sample)["routes"]["GET /"]
    assert (row["min_ms"], row["max_ms"]) == (2**53, 2**53 + 2)
    assert type(row["min_ms"]) is type(row["max_ms"]) is int
    assert snap.capture(*poll(done(1, ms=2**53), done(2, ms=2**53 + 1))) is None


def test_rank_checks_allow_rounded_global_values_and_unrounded_checkout_median():
    for n in (1, 2, 3):
        for seq in combinations_with_replacement((0, 1, 2, 99.9, 100, 100.1, 179.9, 180, 999.9, 1000), n):
            sample = poll(*(done(i, "POST /cart/checkout", ms) for i, ms in enumerate(seq)))
            assert snap.capture(*sample) is not None, seq
    sample = poll(done(1, "POST /cart/checkout", 1))
    result = snap.capture(*sample)
    assert not snap.validate({**sample[0], "p99_ms": 2}, result)
    assert not snap.validate({**sample[0], "checkout_p50_ms": 2}, result)
    result["routes"]["POST /cart/checkout"].update(eq100=1)
    assert not snap.validate(sample[0], result)


@pytest.mark.parametrize("key", ["http.req.id", "timestamp", "http.req.method", "session"])
def test_legacy_row_can_be_counted_by_monitor_but_not_an_identified_request(key):
    event = done(1)
    del event[key]
    assert snap.capture(*poll(event)) is None


def test_reject_unmatched_rows_corruption_or_truncation(monkeypatch):
    stats, rows, text = poll(done(1), done(2))
    assert snap.capture(stats, (rows[0], rows[0]), text) is None
    for changes in ({"end_ns": 1}, {"session": "other"}, {"method": "POST"}, {"took_ms": True}):
        assert snap.capture(stats, (replace(rows[0], **changes), rows[1]), text) is None
    for bad in (
        text.splitlines()[0],
        text[:-1],
        text + "\n" + text.splitlines()[0],
        text + "\n" + json.dumps(done(1, ms=2)),
        text + '\n{"message":"partial"',
        text.replace('"message":', '"message":"different","message":', 1),
        text.replace("private-1", "private-3"),
        text.replace("123456789", "123456780"),
    ):
        assert snap.capture(stats, rows, bad) is None
    assert snap.capture({**stats, "p99_ms": 1000}, rows, text) is None
    monkeypatch.setattr(snap, "MAX_BYTES", len(text))
    assert snap.capture(stats, rows, text)
    assert snap.capture(stats, rows, text + " ") is None
    monkeypatch.setattr(snap, "MAX_REQUESTS", 1)
    assert snap.capture(stats, rows, text) is None


@pytest.mark.parametrize(
    "change", ["version", "extra", "route", "field", "negative", "bool", "float", "status", "slow", "overlap"]
)
def test_strict_snapshot_schema_and_conservation(change):
    sample = poll(done(1))
    view = snap.capture(*sample)
    row = view["routes"]["GET /"]
    if change == "version":
        view["version"] = True
    elif change == "extra":
        view["debug"] = "private"
    elif change == "route":
        view["routes"]["unknown"] = view["routes"].pop("other")
    elif change == "field":
        row["extra"] = row.pop("eq100")
    elif change == "negative":
        row["eq100"] = -1
    elif change == "bool":
        row["eq100"] = False
    elif change == "float":
        row["n"] = 1.0
    elif change == "status":
        row["s3"] = 1
    elif change == "slow":
        row["ge1000"] = 1
    elif change == "overlap":
        row.update(gt100=1, eq100=1)
    assert not snap.validate(sample[0], view)


def test_reject_different_page_order_or_status_marginals():
    sample = poll(done(1, "GET /cart", 20), done(2, "POST /cart/checkout", 200, 500))
    stats, rows, body = sample
    for key in ("observation_revision", "traffic_scope", "summary_revision"):
        assert snap.capture({**stats, key: "unknown"}, rows, body) is None
    assert snap.capture({**stats, "observation_error": "inconsistent_frontend_window"}, rows, body) is None
    for a, b in (("GET /cart", "GET /"), ("POST /cart/checkout", "POST /cart")):
        view = snap.capture(*sample)
        routes = view["routes"]
        routes[a], routes[b] = routes[b], routes[a]
        assert not snap.validate(stats, view)
    # Totals and status counts still balance, but a slow success would be impossible.
    assert not snap.validate({**stats, "slow_non_error": 1}, snap.capture(*sample))
