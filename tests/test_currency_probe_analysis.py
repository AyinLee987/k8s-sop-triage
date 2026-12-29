"""Hand-built R173 controls, paired stresses, coverage gaps and stop decisions."""

import json
from copy import deepcopy

import pytest

from scripts import currency_probe_analysis as score

MS = 1_000_000


def sample(low, delayed):
    hot = low or delayed
    return {
        "quota_m": 25 if low else 200,
        "hits": 1 if low else 0,
        "periods": 8,
        "rpc": {
            "n": 240,
            "failures": 0,
            "late": 0,
            "p50_ns": MS,
            "p95_ns": MS * (200 if delayed else 26 if low else 1),
        },
        "tcp": {
            "n": 30,
            "failures": 0,
            "late": 0,
            "slow25": 24 if delayed else 6,
            "slow100": 23 if delayed else 0,
        },
        "probe": {
            "n": 5,
            "failures": 0,
            "unknown": 0,
            "slow25": 4 if hot else 1,
            "slow100": 4 if delayed else 0,
        },
    }


def windows(batch):
    low = "B" if batch == 1 else "A"
    return [
        {"stage": i, "delay": t, **{k: sample(k == low, k == t) for k in "AB"}}
        for i, t in enumerate((None, "A", None, "B", None), 1)
    ]


@pytest.mark.parametrize(
    "batch,low,stock,combined,pure", [(1, "B", "A", 4, 2), (2, "A", "B", 2, 4)]
)
def test_bands_and_recovery(batch, low, stock, combined, pure):
    raw = windows(batch)
    original = deepcopy(raw)
    summary = score.analyze(batch, raw)
    assert raw == original and summary["windows"] == raw
    assert json.loads(json.dumps(summary)) == summary
    assert summary["activated"] == [1, 3, 5]
    assert not summary["stop"] and not summary["excluded"]
    main = summary["bands"]["25"]
    sensitivity = summary["bands"]["100"]
    assert main["slow_on_cpu"] == [1, 3, 5]
    assert sensitivity["slow_on_cpu"] == []
    assert main["probe"]["both"] == [pure]
    assert main["probe"]["hits"] == [combined]
    assert main["probe"]["false"] == sorted([1, 3, 5, pure])
    assert main["cfs"]["hits"] == [pure]
    assert main["cfs"]["false"] == []
    assert main["tcp"]["hits"] == [2, 4]
    assert main["tcp"]["false"] == []
    assert main["restored"] == [combined] and main["new_false"] == []
    assert sensitivity["restored"] == []
    assert sensitivity["rows"][combined - 1][low]["tcp"] == "both"
    assert main["rows"][combined - 1][low]["throttled"]
    assert main["rows"][pure - 1][stock]["tcp"] == "entry"
    assert main["rows"][0][low] == {
        "throttled": True,
        "probe_band": "slow",
        "tcp_band": "fast",
        "probe": "entry",
        "cfs": "both",
        "tcp": "cpu",
    }
    raw[0][low]["hits"] = 0
    assert summary["windows"] == original


def test_cpu_trigger_exact_fraction_and_inclusive_difference():
    raw = windows(1)
    raw[0]["A"].update(hits=2, periods=16)
    raw[2]["A"].update(hits=2, periods=17)
    raw[4]["B"]["rpc"]["p95_ns"] -= 1
    out = score.analyze(1, raw)
    assert out["activated"] == [3] and not out["stop"]
    assert score.combine(out, score.analyze(2, windows(2))) == {
        "passed": False,
        "blockers": [[1, "cpu_not_repeated"]],
    }
    raw[2]["A"]["periods"] = 12
    assert score.analyze(1, raw)["stop"]


def test_branches_only_reopen_when_ambiguous_and_rpc_over_threshold():
    raw = windows(1)
    raw[0]["B"]["rpc"]["p95_ns"] = 25 * MS
    raw[2]["B"]["probe"]["slow25"] = 3
    raw[4]["B"]["tcp"]["slow25"] = 7
    raw[1]["A"]["tcp"].update(slow25=0, slow100=0)
    raw[3]["B"]["tcp"].update(slow25=6, slow100=0)
    result = score.analyze(1, raw)
    rows = result["bands"]["25"]["rows"]
    assert rows[0]["B"]["probe"] == "none"
    assert rows[2]["B"]["probe_band"] == "undetermined"
    assert rows[2]["B"]["tcp"] == "none"
    assert rows[4]["B"]["tcp"] == "both"
    assert rows[1]["A"]["tcp"] == "entry"
    assert rows[3]["B"]["tcp"] == "cpu"
    assert score.combine(result, score.analyze(2, windows(2)))["blockers"] == [
        [1, "no_entry_recovered"]
    ]


def test_primary_gate_is_paired_and_exposure_to_false_checks_is_counted_once():
    raw = windows(2)
    first = score.analyze(1, windows(1))
    second = score.analyze(2, raw)
    assert score.combine(first, second) == {"passed": True, "blockers": []}
    raw[0]["A"]["tcp"]["slow25"] = 30
    raw[0]["B"].update(hits=1, periods=16)
    raw[0]["B"]["tcp"]["slow25"] = 30
    raw[0]["B"]["probe"]["slow25"] = 5
    raw[0]["B"]["rpc"]["p95_ns"] = 26 * MS
    second = score.analyze(2, raw)
    assert second["bands"]["25"]["new_false"] == [1]
    assert score.combine(first, second) == {
        "passed": False,
        "blockers": [[2, "additional_false_entry"]],
    }
    second["bands"]["25"]["new_false"].clear()
    with pytest.raises(ValueError):
        score.combine(first, second)
    with pytest.raises(ValueError):
        score.combine(first, first)


@pytest.mark.parametrize(
    "field,changes,reason",
    [
        ("rpc", {"failures": 1, "p50_ns": None, "p95_ns": None}, "rpc_failures"),
        ("rpc", {"late": 1}, "rpc_late"),
        ("tcp", {"failures": 1}, "tcp_failures"),
        ("tcp", {"late": 1}, "tcp_late"),
        ("probe", {"n": 4}, "probe_sparse"),
        ("probe", {"unknown": 1}, "probe_unknown"),
        ("probe", {"failures": 2}, "probe_failures"),
    ],
)
def test_entire_window_is_excluded_when_peer_is_affected(field, changes, reason):
    raw = windows(1)
    for w in raw:
        w["A"][field].update(changes)
    result = score.analyze(1, raw)
    assert result["stop"] and result["activated"] == []
    assert result["excluded"] == [
        {"stage": i, "A": [reason], "B": []} for i in range(1, 6)
    ]
    for block in result["bands"].values():
        assert block["rows"] == [] and block["restored"] == []
        assert block["probe"]["none"] == []


@pytest.mark.parametrize(
    "field,changes",
    [
        ("", {"unexpected": 1}),
        ("", {"hits": True}),
        ("", {"periods": 0}),
        ("", {"hits": 9}),
        ("", {"quota_m": 25}),
        ("rpc", {"failures": 1}),
        ("rpc", {"n": 239}),
        ("rpc", {"late": 241}),
        ("rpc", {"p50_ns": None}),
        ("rpc", {"p95_ns": -1}),
        ("rpc", {"p50_ns": 2 * MS}),
        ("tcp", {"n": 30.0}),
        ("tcp", {"slow25": 31}),
        ("tcp", {"slow100": 7}),
        ("probe", {"unknown": 6}),
        ("probe", {"slow25": 6}),
        ("probe", {"n": False}),
    ],
)
def test_fail_closed_for_bad_counts(field, changes):
    raw = windows(1)
    row = raw[0]["A"]
    (row[field] if field else row).update(changes)
    with pytest.raises(ValueError):
        score.analyze(1, raw)


@pytest.mark.parametrize(
    "batch,mutation",
    [
        (True, {}),
        (2, {}),
        (1, {"stage": True}),
        (1, {"delay": "A"}),
        (1, {"extra": "noise"}),
    ],
)
def test_validate_fixed_order_and_quota_swap(batch, mutation):
    raw = windows(1)
    raw[0].update(mutation)
    with pytest.raises(ValueError):
        score.analyze(batch, raw)
    with pytest.raises(ValueError):
        score.analyze(1, windows(1)[:-1])
