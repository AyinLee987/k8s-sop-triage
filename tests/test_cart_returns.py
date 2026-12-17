"""Check that a handler invocation cannot stand in for a method or dispatch return."""

import json
from copy import deepcopy
from itertools import combinations
from math import comb

import pytest
from test_cart_route_guards import rows as original

from experiments.business import cart_returns as returns
from experiments.business import cart_route


def rows():
    panel = original()
    for r in panel:
        code = "OK" if r["case"] == "ok" else "Unimplemented"
        r.update(
            method_return=code if r["handled"] else "",
            dispatch_return=code if r["intercepted"] else "",
            inner_client=code,
        )
    method = panel[3]
    after = {**deepcopy(method), "case": "after", "method_return": "OK"}
    client = {**deepcopy(after), "case": "client", "dispatch_return": "OK", "inner_client": "OK"}
    return [*panel[:-1], after, client, panel[-1]]


def test_independent_pair_counts_and_two_minimal_return_observations():
    panel = rows()
    frozen = deepcopy(panel)
    r = returns.measure(panel)
    assert panel == frozen and r == returns.measure(panel[::-1])
    assert r["summary"] == {
        "requests": 7,
        "identical_failures": 6,
        "pairs": 15,
        "caller_only": 0,
        "registry_and_entry": 12,
        "add_method": 14,
        "add_dispatch": 14,
        "add_both": 15,
    }
    assert r["original_pairs"] == 6
    assert len(r["separation"]["comparisons"]) == 128
    assert r["separation"]["smallest_complete_sets"] == [
        ["registered", "method_return", "dispatch_return"],
        ["registered", "method_return", "inner_client"],
    ]
    for marker in ("unknown service", "rpc error", "request_id", "hipstershop", "GetSupportedCurrencies"):
        assert marker not in json.dumps(r)
    for trial in r["separation"]["comparisons"]:
        groups = {}
        for row in frozen[:-1]:
            key = tuple(row[f] for f in trial["fields"])
            groups[key] = 1 + groups.get(key, 0)
        assert trial["distinct_pairs"] == comb(6, 2) - sum(comb(n, 2) for n in groups.values())


def test_every_caller_failure_is_equal_and_three_entered_failures_share_all_four_old_observations():
    panel = rows()
    for left, right in combinations(panel[:-1], 2):
        assert all(left[f] == right[f] for f in ("error", "rpcs", "http", "warning"))
    triple = panel[3:6]
    assert all(row["handled"] == 1 for row in triple)
    assert len({tuple(r[f] for f in cart_route._SIGNALS) for r in triple}) == 1
    assert len({(r["method_return"], r["dispatch_return"]) for r in triple}) == 3
    # All server observations agree even though the last client failed.
    assert all(panel[-2][f] == panel[-1][f] for f in returns._SIGNALS)


def test_experiment_labels_and_succeeded_requests_cannot_enter_the_failure_metric(monkeypatch):
    separate = cart_route._separation
    seen = []

    def projected(failed, signals=cart_route._SIGNALS):
        if len(failed) == 6:
            assert all(set(r) == set(returns._SIGNALS) for r in failed)
            assert "case" not in signals and "http" not in signals
            seen.append(1)
        return separate(failed, signals)

    monkeypatch.setattr(cart_route, "_separation", projected)
    returns.measure(rows())
    assert seen == [1]


@pytest.mark.parametrize(
    "key,value",
    [
        ("case", "unsupported"),
        ("case", "ok"),
        ("registered", "unknown"),
        ("intercepted", True),
        ("handled", 1.0),
        ("tap", 0),
        ("method_return", "Unimplemented"),
        ("dispatch_return", "OK"),
        ("inner_client", "OK"),
        ("http", 200),
        ("error", "changed"),
        ("warning", 0),
        ("id", "private"),
        ("rpcs", []),
    ],
)
def test_inconsistent_counter_truth_or_outer_appearance_invalidates_the_panel(key, value):
    panel = rows()
    panel[4][key] = value
    with pytest.raises(ValueError):
        returns.measure(panel)


@pytest.mark.parametrize("index", range(7))
def test_every_control_including_success_is_required(index):
    panel = rows()
    panel.pop(index)
    with pytest.raises(ValueError):
        returns.measure(panel)


def test_repeats_and_output_are_checked_without_exposing_build_details(monkeypatch, tmp_path, capsys):
    ordered = rows()
    panels = iter([ordered, ordered[::-1]])
    monkeypatch.setattr(returns, "capture", lambda source: next(panels))
    target = tmp_path / "report.json"
    args = ["--source", "unused", "--out", str(target), "--repeats", "2"]
    returns.main(args)
    payload = json.loads(target.read_bytes())
    assert payload["repeats"] == 2 and payload["synthetic"] and payload["summary"]["requests"] == 7
    before = target.read_bytes()
    with pytest.raises(SystemExit):
        returns.main(args)
    assert target.read_bytes() == before

    def broken(source):
        raise RuntimeError("private-details")

    monkeypatch.setattr(returns, "capture", broken)
    missing = tmp_path / "missing.json"
    with pytest.raises(SystemExit):
        returns.main(["--source", "unused", "--out", str(missing)])
    assert "private-details" not in capsys.readouterr().err and not missing.exists()
