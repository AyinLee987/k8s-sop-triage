import json

import pytest

from scripts import ads_replay as a


def sample(frontend=10, client=20, ad=False):
    return [1_000, client * a.MS, 200, True, ad, frontend, False]


def cohorts():
    data = []
    for target in ("A", "B"):
        row = {"target": target}
        for phase, size in a.SIZES.items():
            pairs = []
            for seq in range(1, size + 1):
                product = seq % 2 == 0
                reference = sample(ad=product)
                curr = sample(15, 27, ad=product)
                if phase != "healthy":
                    curr = sample(40, 55)
                    curr[6] = True
                pairs.append([curr, reference] if target == "A" else [reference, curr])
            row[phase] = pairs
        data.append(row)
    return data


def test_paired_median_nearest_rank_and_inclusive_thresholds():
    pairs = [
        [sample(110, 2), sample(109, 6)],
        [sample(180, 3), sample(200, 10)],
        [sample(700, 8), sample(700, 10)],
    ]
    # Median of differences is 0. Difference of medians would be -20.
    f = a.route(pairs, "A")
    assert f["frontend_paired_ms"] == 0
    assert f["client_paired_ms"] == -4
    assert f["target"]["ge110"] == 3 and f["target"]["ge180"] == 2
    assert f["control"]["ge110"] == 2 and f["control"]["ge180"] == 2
    assert a.route(pairs, "B")["client_paired_ms"] == 4
    assert a.p95(list(range(32, 0, -1))) == 31
    assert a.p95(list(range(1, 21))) == 19
    assert a.p95(list(range(1, 84))) == 79


def test_prefix_of_switch_preserves_pairs_and_missing_route():
    first = [[sample(180), sample(111)]]
    one = a.summary(first, "B")
    assert one["home"]["frontend_paired_ms"] == -69
    assert one["product"]["pairs"] == 0
    assert one["product"]["frontend_paired_ms"] is None
    assert one["product"]["target"]["frontend_p95_ms"] is None
    three = a.summary(first + [[sample(), sample(ad=True)]] + first, "B")
    assert three["home"]["pairs"] == 2
    assert three["product"]["pairs"] == 1
    assert three["product"]["target"]["ads"] == 1


def test_both_directions_and_frontend_threshold():
    result = a.summarize(cohorts())
    assert result["valid"]
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result["gates"] == {
        "home": {"median_ge25": True, "slow_ge4pp": False},
        "product": {"median_ge25": True, "slow_ge4pp": False, "ad_loss_ge90pp": True},
    }
    for iteration in result["rounds"]:
        assert iteration["late"]["home"]["pairs"] == 83
        assert iteration["late"]["home"]["target"]["warnings"] == 83
        assert iteration["early"]["product"]["target"]["ads"] == 0
        assert iteration["early"]["product"]["control"]["ads"] == 32
        effects = iteration["effects"]["late"]
        assert effects["home"]["frontend_shift_ms"] == 25
        assert effects["home"]["client_shift_ms"] == 28
        assert effects["product"]["ad_loss_pp"] == 100
    data = cohorts()
    # A large client shift, an effect during the early window, or an
    # effect for A alone cannot satisfy B's late frontend condition.
    for pair in data[1]["late"][::2]:
        pair[1][5] = 39
    result = a.summarize(data)
    assert not result["gates"]["home"]["median_ge25"]
    assert result["gates"]["product"]["median_ge25"]


def test_exact_pp_shifts_exclude_healthy_baseline_and_use_control():
    data = cohorts()
    for side, iteration in enumerate(data):
        for pair in iteration["late"][1:9:2]:
            pair[side][5] = 180
        for pair in iteration["late"][1:17:2]:
            pair[side][4] = True
    report = a.summarize(data)
    product = report["gates"]["product"]
    assert product["slow_ge4pp"] and product["ad_loss_ge90pp"]
    assert (
        report["rounds"][1]["effects"]["late"]["product"]["ge180_shift_pp"] == 400 / 83
    )
    # Lower the within-window ad loss in B to 74/83 and account for
    # one prior slow response on 60 healthy requests.
    data[1]["late"][17][1][4] = True
    data[1]["healthy"][1][1][5] = 180
    report = a.summarize(data)
    assert report["valid"]
    assert not report["gates"]["product"]["ad_loss_ge90pp"]
    assert not report["gates"]["product"]["slow_ge4pp"]
    data[1]["healthy"][1][1][5] = 15
    data[1]["late"][1][0][5] = 180
    assert not a.summarize(data)["gates"]["product"]["slow_ge4pp"]


@pytest.mark.parametrize(("column", "invalid"), [(2, 0), (2, 503), (3, False)])
def test_failures_remain_in_denominator_and_suppress_gates(column, invalid):
    rows = cohorts()
    rows[0]["early"][1][0][column] = invalid
    report = a.summarize(rows)
    item = report["rounds"][0]["early"]["product"]
    assert item["pairs"] == 32 and item["complete"] == 31
    assert item["target"]["warnings"] == 32
    assert item["target"]["failed"] == int(column == 2)
    assert item["target"]["main"] == 32 - int(column == 3)
    assert not report["valid"] and report["gates"] is None


def test_missing_reference_ads_or_a_missing_pair_invalidates_measurement():
    for phase, side in (("healthy", 0), ("healthy", 1), ("late", 1), ("early", 1)):
        data = cohorts()
        data[0][phase][1][side][4] = False
        assert a.summarize(data)["gates"] is None
    data = cohorts()
    data[1]["early"].pop()
    report = a.summarize(data)
    assert report["rounds"][1]["early"]["product"]["pairs"] == 31
    assert not report["valid"] and report["gates"] is None
    data[1]["late"] = []
    report = a.summarize(data)
    assert report["rounds"][1]["effects"]["late"]["home"] is None
    assert not report["valid"] and report["gates"] is None


@pytest.mark.parametrize(
    ("column", "value"),
    [(0, -1), (1, True), (2, 99), (2, 600), (3, 0), (4, 1), (5, 1.5), (6, None)],
)
def test_reject_malformed_observations(column, value):
    bad = sample()
    bad[column] = value
    with pytest.raises(ValueError):
        a.summary([[sample(), bad]], "A")


def test_reject_missing_identity_or_unpaired_row():
    rows = cohorts()
    rows[1]["target"] = "A"
    with pytest.raises(ValueError):
        a.summarize(rows)
    with pytest.raises(ValueError):
        a.summary([[sample()]], "A")
    with pytest.raises(ValueError):
        a.route([], "other")


def records():
    data = []
    for target in ("A", "B"):
        i = int(target == "B")
        pairs = []
        for q in range(1, a.SPAN + 1):
            pair = [sample(ad=q % 2 == 0), sample(ad=q % 2 == 0)]
            if q > 123:
                pair[i][4] = False
                pair[i][6] = True
            pairs.append(pair)
        clock = {
            "before": 123,
            "after": 124,
            "issued_ns": 122 * a.SECOND,
            "returned_ns": 123 * a.SECOND,
            "absent_ns": 125 * a.SECOND,
            "absent_seq": 126,
            "marker120": 248,
            "marker600": 728,
            "first120": 253,
            "first600": 733,
        }
        data.append(
            {
                "target": target,
                "clock": clock,
                "pairs": pairs,
                "recovery": [pairs[128:136], pairs[:8]],
            }
        )
    return data


def test_replay_markers_require_independent_guards_and_keep_route_parity():
    assert a.first_odd(110 * a.SECOND, 116, 240, 120) == 245
    assert a.first_odd(118 * a.SECOND, 118, 234, 120) == 243
    assert a.first_odd(119 * a.SECOND + 1, 117, 238, 120) == 245
    d = records()
    d[0]["pairs"][252][0][0] = 7890
    result = a.replay(d)
    assert result["valid"] and result["gates"]["product"]["ad_loss_ge90pp"]
    for item in result["schedule"]:
        assert item["switch_first"] == 124
        assert item["switch"]["product"]["pairs"] == 13
        assert item["switch"]["product"]["control"]["ads"] == 13
        assert item["switch"]["home"]["control"]["ads"] == 0
        assert item["recovery_attempts"] == 2
    assert result["schedule"][0]["max_pair_start_gap_ns"] == 6890
    assert result["rounds"][0]["early"]["home"]["target"]["max_late_ns"] == 7890


@pytest.mark.parametrize(
    "key,value",
    [
        ("before", 119),
        ("after", 122),
        ("returned_ns", 126 * a.SECOND),
        ("absent_seq", 123),
        ("first120", 252),
        ("first600", 735),
        ("marker600", 840),
        ("absent_ns", True),
    ],
)
def test_replay_rejects_edited_cutoffs(key, value):
    d = records()
    d[1]["clock"][key] = value
    with pytest.raises(ValueError):
        a.replay(d)


def test_replay_needs_final_recovery_and_full_series():
    d = records()
    d[0]["recovery"].pop()
    with pytest.raises(ValueError):
        a.replay(d)
    d = records()
    d[1]["pairs"].pop()
    with pytest.raises(ValueError):
        a.replay(d)
    d = records()
    d[0]["pairs"][-1][1][0] = a.SECOND
    with pytest.raises(ValueError):
        a.replay(d)
