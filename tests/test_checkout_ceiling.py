from copy import deepcopy

import pytest

from scripts import checkout_ceiling as c

M = c.MS


def amounts(x, y):
    return {s: c.summarize([v * M] * 12) for s, v in zip("AB", (x, y), strict=True)}


def test_bins_are_not_interchangeable_at_boundaries():
    raw = [180 * M - 1, 180 * M, 250 * M, 250 * M + 1] * 3
    assert c.summarize(raw) == {"180": 9, "250": 3, "median_ns": 215 * M}
    raw[0] = True
    with pytest.raises(ValueError):
        c.summarize(raw)
    with pytest.raises(ValueError):
        c.summarize(raw[1:])


def test_formal_order_times_exclude_adds_and_both_warmups():
    cases = [
        [i, "BA"[i % 2], 0, 456 * M, 996 * M if i < 2 else (40 + i) * M, True]
        for i in range(26)
    ]
    row = {"payload": [None, None, cases]}
    assert c.measure(row) == amounts(54, 53)
    cases[2][-1] = False
    with pytest.raises(ValueError):
        c.measure(row)
    cases[2][-1] = True
    cases[3][0] = 4
    with pytest.raises(ValueError):
        c.measure(row)


def test_previous_control_changes_only_after_the_next_reset():
    levels = [
        amounts(90, 190),
        amounts(190, 290),
        amounts(90, 415),
        amounts(50, 275),
        amounts(50, 310),
        amounts(55, 283),
    ]
    a = c.compare("-TM-M-", levels)
    assert [r["baseline"] for r in a] == [1, 1, 1, 4, 4]
    assert [r["later"] for r in a] == [4, 4, None, 6, None]
    assert [r["target"] for r in a] == ["AB", "B", "", "B", ""]
    other = deepcopy(levels)
    other[3] = amounts(715, 230)
    b = c.compare("-TM-M-", other)
    assert a[0]["follow_up"] != b[0]["follow_up"]
    assert a[0]["predicted"] == b[0]["predicted"]
    assert a[3]["predicted"] != b[3]["predicted"]


def test_same_slowdown_remains_real_when_differencing_cancels_it():
    before = amounts(60, 195)
    changes = c.contrast(amounts(360, 495), before)
    assert c.classify(changes, "own", 1) == {
        "180": "A",
        "250": "AB",
        "either": "AB",
        "median": "AB",
    }
    assert c.classify(changes, "relative", 1) == {
        "180": "A",
        "250": "",
        "either": "A",
        "median": "",
    }
    assert c.classify(c.contrast(amounts(60, 220), before), "own", 1)["median"] == "B"


def test_shared_delay_can_alert_for_a_different_bin_in_each_direction():
    d = c.contrast(amounts(199, 275), amounts(99, 195))
    assert c.classify(d, "relative", 1) == {
        "180": "A",
        "250": "B",
        "either": "AB",
        "median": "",
    }


def test_one_extra_order_trigger_and_two_order_sensitivity():
    one = amounts(12, 23)
    one["B"] = c.summarize([23 * M] * 11 + [181 * M])
    changes = c.contrast(one, amounts(12, 23))
    assert c.classify(changes, "own", 1)["either"] == "B"
    assert not c.classify(changes, "own", 2)["either"]
    with pytest.raises(ValueError):
        c.classify(changes, "own", True)


@pytest.mark.parametrize(
    "code,scope",
    [
        ("P", "AB"),
        ("X", "AB"),
        ("T", "AB"),
        ("Q", "AB"),
        ("L", "A"),
        ("D", "A"),
        ("M", "B"),
        ("-", ""),
    ],
)
def test_scope_follows_exposure_not_detector(code, scope):
    rows = c.compare("-" + code + "-", [amounts(42, 79)] * 3)
    assert rows[0]["target"] == scope
    assert c.describe(rows)["positive"] == len(scope)


def test_reporting_counts_false_alarms_and_reversals():
    normal = amounts(20, 210)
    rows = c.compare("-DL-", [normal, amounts(180, 210), amounts(220, 280), normal])
    assert c.score(rows, "own", 1, "250") == {
        "hits": 0,
        "extra": 1,
        "exact": 1,
        "shared": [0, 0, 0],
        "fixed": 0,
        "broken": 3,
        "net": -3,
    }
    assert c.score(rows, "own", 1, "either")["net"] == -1


def test_all_three_public_sources_have_repeatable_ordered_windows():
    data = c.analyze()
    assert set(data) == {"166", "169", "151"}
    for group, n, total, hit in (
        ("166", 10, 10, 6),
        ("169", 10, 10, 6),
        ("151", 12, 18, 10),
    ):
        a = data[group]["score"]
        assert (a["windows"], a["positive"], a["negative"]) == (n, total, n * 2 - total)
        assert a["also_vs_later"] == len(a["increased"]) == total
        assert a["missed"] == a["saturated"]
        assert a["missed_at_ceiling"] == total - hit
        for policy in a["policy"].values():
            assert policy["1"] == policy["2"]
        own = a["policy"]["own"]["1"]
        assert own["180"]["hits"] == hit
        assert own["either"] == own["median"]
        assert own["either"]["exact"] == n
        assert own["either"]["fixed"] == total - hit
        assert own["either"]["broken"] == 0
        assert all(
            r["extra"] == 0
            for methods in a["policy"].values()
            for r in methods["1"].values()
        )
