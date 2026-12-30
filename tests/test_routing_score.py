"""A structured mismatch, a wording preference and a successful diagnosis are distinct."""

from copy import deepcopy

import pytest

from scripts import routing_score as r


def fixture():
    return {
        "source": {"side": "network", "signal": "app", "truth": "app", "passed": False},
        "offsets": [[1, 1, 10], [0, 5, 12], [0, 5, 18], [0, 9, 18]],
        "cheap": {"network": {"service": 1, "term": 2, "both": 2, "stance": 0}},
    }


def pair(net, app):
    return [{"network": n, "app": a} for n, a in zip(net, app, strict=True)]


def test_location_and_direction_are_separate():
    d = fixture()
    gold = pair([3, 3], [1, 1])
    p = r.examine(d, gold, gold)
    assert p["alert"] and p["reference_conflict"]
    assert p["order"] == "app_then_network"
    assert p["target_location"] == [0, 5]
    options = p["pointers"]
    assert not options["term"]["hit"] and options["term"]["line_hit"]
    assert options["term"]["window_hit"] and not options["service"]["window_hit"]
    assert options["agreement"]["hit"] and options["agreement"]["window_read"] == 3
    assert options["stance"]["window_read"] == 0
    assert r.compare(d, 1, 1)["window_read"] == r.compare(d, 4, 4)["window_read"] == 2
    d["source"].update(truth="network", passed=True)
    assert r.examine(d, gold, gold) == p
    d["source"]["side"] = "app"
    p = r.examine(d, gold, gold)
    assert not p["alert"] and p["text_alert"] and "pointers" not in p
    d["source"]["signal"] = None
    p = r.examine(d, gold, gold)
    assert p["opposite"] is None and not p["alert"] and "text_alert" not in p


@pytest.mark.parametrize(
    ("values", "status"),
    [([1, 2], "split"), ([2, None], "missing"), ([0, 0], "neither")],
)
def test_no_reference_not_a_hit_even_for_two_identical_guesses(values, status):
    rows = pair(values, [0, 0])
    p = r.examine(fixture(), rows, rows)
    assert p["order"] == status and p["alert"]
    assert not p["pointers"]["agreement"]["hit"]
    assert not p["pointers"]["first_run"]["line_hit"]


def test_consider_only_if_stable_and_better():
    g = pair([3, 3], [0, 0])
    ds = {str(i): r.examine(fixture(), g, g) for i in range(5)}
    targets = set(ds)

    def ok():
        return r.decision(ds, r.totals(ds.values()), targets)["consider_validation"]

    assert ok()
    row = ds["0"]
    row["pointers"]["agreement"] = r.compare(fixture(), 3, 2)
    assert not ok()
    row["pointers"]["agreement"] = r.compare(fixture(), 3, 3)
    for v in ds.values():
        v["pointers"]["stance"] = deepcopy(v["pointers"]["agreement"])
    assert not ok()


def test_locked_input_counts_do_not_credit_missing_windows():
    m = r.s.load_inputs()["records"]
    old = [v["source"] for k, v in m.items() if k.startswith("316-")]
    new = [v["source"] for k, v in m.items() if k.startswith("318-")]
    assert len(old) == 34 and not any(r.direction(v) for v in old)
    assert len(new) == 18 and sum(r.direction(v) is not None for v in new) == 15
    assert sum(r.trigger(v) for v in new) == 5


def test_released_matches_and_public_location_references():
    from scripts import jitter_trace as old

    data = r.verified()
    records = r.s.load_inputs()["records"]
    assert data["decision"]["consider_validation"]
    assert data["decision"]["stable_hits"] == 5 and data["decision"]["best_simple"] == 4
    assert data["orders"] == {"network": 12, "app": 4, "missing": 2}
    assert data["cost"]["reference"]["issues"] == 2
    assert data["cost"]["locator"]["issues"] == 4
    assert data["cost"]["triggered_only"]["with_usage"] == 10
    assert data["old"]["coverage"] == {
        "service": 34,
        "term": 34,
        "both": 32,
        "stance": 18,
    }
    for k in data["decision"]["triggered"]:
        v = data["reports"][k]
        _, case, arm, i = k.split("-")
        assert v["target_location"] == [0, old.PASSAGES[(case, arm, int(i))][0]]
        assert v["pointers"]["agreement"]["location"] == v["target_location"]
    early = "318-H02-G-1"
    assert r.at(records[early], data["reports"][early]["reference"]["app"]) == [0, 54]
    assert old.PASSAGES[("H02", "G", 1)][0] == 56
    control = [v for v in data["reports"].values() if v["signal"] and not v["alert"]]
    assert len(control) == 10 and sum(v["text_alert"] is False for v in control) == 8
    assert sum(v["text_alert"] is True for v in control) == 0
    assert (
        sum(
            v["reference_conflict"] is False and v["text_alert"] is False
            for v in control
        )
        == 6
    )
    assert data["reports"]["318-H03-original-1"]["pointers"]["both"]["location"] == [
        0,
        68,
    ]
