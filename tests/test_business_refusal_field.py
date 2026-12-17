"""Only synthetic measurements. Capture failures must stay in the denominator."""

import json
from copy import deepcopy

import pytest
from test_business_refusal_owner import cohort

from experiments.business import refusal_field as field
from experiments.business import refusal_followup as policy


def trials():
    return {**cohort(), "version": 3}


def pack(data):
    # Synthetic origin labels are created before any intentional transport corruption.
    out = {"batch": "0123456789abcdef", "profile": "uniform", **data}
    out["trials"] = [
        {
            key: {"source": f"{out['batch']}/{out['profile']}/{i}/{key}", "rows": rows}
            if rows is not None
            else None
            for key, rows in block.items()
        }
        if isinstance(block, dict)
        else block
        for i, block in enumerate(data["trials"])
    ]
    return out


def compare(data):
    return field.compare(pack(data))


def test_clean_waves_reproduce_the_four_original_budgets():
    data = trials()
    original = deepcopy(data)
    result = compare(data)
    assert data == original
    assert result["blocks"] == 1 and result["orders"] == 80
    assert result["by_extra_budget"] == [
        {**row, "invalid": 0, "missing": 0, "misplaced": 0}
        for row in policy.compare(cohort())["by_extra_budget"]
    ]
    assert set(result["by_arm"]) == {"G011", "G110", "G111", "H110", "H111"}


def test_drift_outside_calibration_range_does_not_preselect_evidence():
    data = trials()
    data["trials"][0]["H011"][1].update(total_us=324000, http_ms=330)
    with pytest.raises(ValueError):
        policy.compare({**data, "version": 2})
    assert compare(data) == compare(trials())


def test_plausible_different_outcome_counts_against_the_design():
    data = trials()
    block = data["trials"][0]
    block["G101"] = deepcopy(block["G100"])  # Shortening refusal alone now suffices.
    result = compare(data)
    for row in result["by_arm"]["G111"]:
        assert row["unsupported"] == row["reads"] == 1
        assert row["unknown"] == row["invalid"] == 0
    assert result["by_extra_budget"][-1]["correct"] == 4


@pytest.mark.parametrize("duration", [81, 179, 180])
def test_gray_or_mixed_control_means_unknown_not_a_corrupt_page(duration):
    data = trials()
    data["trials"][0]["G100"][2]["http_ms"] = duration
    for row in compare(data)["by_arm"]["G110"]:
        assert row["unknown"] == row["reads"] == 1
        assert row["missing"] == row["invalid"] == 0


@pytest.mark.parametrize("erase", [True, False])
def test_shared_missing_comparison_costs_one_attempt_only_when_requested(erase):
    data = trials()
    block = data["trials"][0]
    if erase:
        del block["H010"]
    else:
        block["H010"] = None
    result = compare(data)
    assert [r["missing"] for r in result["by_extra_budget"]] == [0, 0, 1, 2]
    assert [r["added"] for r in result["by_extra_budget"]] == [0, 2, 4, 5]
    assert result["by_extra_budget"][-1]["reads"] == 19
    assert result["by_extra_budget"][-1]["correct"] == 3
    assert result["by_extra_budget"][-1]["unknown"] == 2


def test_absent_round_and_unusable_baselines_preserve_all_cases():
    data = trials()
    data["trials"].extend([None, {}, {"G011": []}])
    data["orders"] += 3 * 68
    result = compare(data)
    for i, row in enumerate(result["by_extra_budget"]):
        assert row["cases"] == 20 == row["unknown"] + row["correct"] + row["unsupported"]
        assert row["missing"] == 14 and row["invalid"] == 1
        assert row["reads"] == [14, 16, 18, 19][i]
        assert all(sum(group[i][key] for group in result["by_arm"].values()) == v for key, v in row.items())


@pytest.mark.parametrize(
    "changes",
    [
        {"status": 500},
        {"http_ms": True},
        {"http_ms": -1},
        {"barrier_us": 7000},
        {"own_us": 1},
        {"total_us": 6000},
        {"answer": "other_only"},
    ],
)
def test_bad_observation_is_local_to_the_investigation_requesting_it(changes):
    data = trials()
    data["trials"][0]["G010"][1].update(changes)
    result = compare(data)
    row = result["by_arm"]["G011"][-1]
    assert row["invalid"] == row["unknown"] == 1
    assert row["reads"] == 2
    assert result["by_extra_budget"][-1]["correct"] == 4


def test_fractional_millisecond_rounding_is_allowed():
    data = trials()
    data["trials"][0]["G010"][1]["total_us"] = 5999
    assert compare(data) == compare(trials())


@pytest.mark.parametrize("bad", [None, True, -1, 240001])
def test_unread_slot_corruption_does_not_affect_http_pages(bad):
    data = trials()
    block = data["trials"][0]
    block["G110"][1]["slot_us"] = bad  # HTTP baseline and G111's short_other.
    block["H000"] = [{"bad": "never requested"}]
    assert compare(data) == compare(trials())
    block["H110"][2]["slot_us"] = bad
    result = compare(data)
    assert [r["invalid"] for r in result["by_extra_budget"]] == [0, 1, 1, 1]
    assert [r["reads"] for r in result["by_arm"]["H110"]] == [3, 4, 4, 4]
    assert result["by_arm"]["H111"][-1]["correct"] == 1


def test_no_invented_background_comparison_on_drift_in_original_conditions():
    data = trials()
    block = data["trials"][0]
    block["G100"] = deepcopy(block["H100"])
    result = compare(data)
    for name in ("G110", "G111"):
        row = result["by_arm"][name][-1]
        assert row["unknown"] == row["missing"] == 1
        assert row["reads"] == 5


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 2},
        {"version": 3.0},
        {"revision": "changed"},
        {"orders": 79},
        {"orders": 80.0},
        {"trials": [], "orders": 12},
        {"trials": [{}] * 26, "orders": 4 * (3 + 17 * 26)},
        {"trials": [False]},
        {"trials": [{"G999": None}]},
        {"extra": True},
        {"profile": "custom"},
        {"batch": False},
        {"batch": "test"},
    ],
)
def test_untrustworthy_global_inventory_is_rejected(changes):
    with pytest.raises(ValueError):
        compare({**trials(), **changes})


def test_cli_writes_only_summary_and_refuses_to_overwrite(tmp_path, capsys):
    data = trials()
    data["trials"][0]["G110"] = None
    src, dest = tmp_path / "input.json", tmp_path / "summary.json"
    src.write_text(json.dumps(pack(data)), encoding="utf8")
    field.main([str(src), "--out", str(dest)])
    result = json.loads(dest.read_text(encoding="utf8"))
    assert result == compare(data)
    assert json.loads(capsys.readouterr().out) == result["by_extra_budget"]
    assert "http_ms" not in json.dumps(result)
    with pytest.raises(FileExistsError):
        field.main([str(src), "--out", str(dest)])


@pytest.mark.parametrize("problem", ["batch", "profile", "round", "condition", "shape"])
def test_misplaced_release_cannot_make_the_policy_claim_two_conditions_were_required(problem):
    raw = trials()
    d = pack(raw)
    block = d["trials"][0]
    page = block["H010"]
    if problem == "condition":
        block["H010"] = block["H011"]
    elif problem == "shape":
        block["H010"] = page["rows"]
    else:
        page["source"] = {
            "batch": "1123456789abcdef/uniform/0/H010",
            "profile": "0123456789abcdef/gray/0/H010",
            "round": "0123456789abcdef/uniform/1/H010",
        }[problem]
    results = field.compare(d)["by_extra_budget"]
    assert [r["misplaced"] for r in results] == [0, 0, 1, 2]
    assert results[-1]["unsupported"] == 0
    assert results[-1]["unknown"] == 2


def test_field_modes_are_distinct_from_calibration(tmp_path):
    for bad in [True, "", 123, "slow+120"]:
        with pytest.raises(ValueError):
            field.lab.verify(tmp_path, 1, field=bad)
    with pytest.raises(ValueError):
        field.lab.verify(tmp_path, 1, field="uniform", owners=True)
    with pytest.raises(SystemExit):
        field.lab.main(
            ["--source", str(tmp_path), "--out", str(tmp_path / "sample"), "--field", "gray", "--owners"]
        )
