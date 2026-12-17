"""Controlled holder changes. Synthetic fixtures only, with deliberately identical HTTP pages."""

import json
from copy import deepcopy

import pytest
from test_business_refusal import sample

from experiments.business import refusal as lab
from experiments.business import refusal_analysis as original
from experiments.business import refusal_owner as study


def block():
    arms = {k: sample(k) for k in lab.ARMS}
    for arm in lab.OWNER_ARMS:
        rows = sample(arm)
        # An independent task holds the slot regardless of the first order's duration.
        if arm[1] == "1":
            for row in rows[1:]:
                row.update(slot_us=240_000, total_us=240_000, http_ms=246)
        arms[arm] = rows
    return arms


def cohort():
    return {"version": 2, "revision": lab.upstream.REVISION, "orders": 80, "trials": [block()]}


def test_unseen_owner_reproduces_all_observations_up_to_the_joint_control(tmp_path):
    data = cohort()
    before = deepcopy(data)
    result = study.compare(data)
    assert data == before
    assert result["original_policy"] == {
        "cases": 5,
        "resolved": 3,
        "unresolved": 2,
        "extra_reads": 14,
        "matched_until_joint": 1,
    }
    g, h = (result["medians"][k] for k in ("G111", "H111"))
    assert {k for k in g if g[k] != h[k]} == {"short_both"}
    assert g["short_both"] == 6 and h["short_both"] == 246
    assert h["release_background"] == 246 and h["release_and_other"] == 6
    assert result["medians"]["H110"]["release_background"] == 6
    src = tmp_path / "trials.json"
    dest = tmp_path / "summary.json"
    src.write_text(json.dumps(data), encoding="utf8")
    study.main([str(src), "--out", str(dest)])
    assert json.loads(dest.read_text(encoding="utf8")) == result
    with pytest.raises(FileExistsError):
        study.main([str(src), "--out", str(dest)])


def test_holds_are_distinct_even_when_the_rejected_order_is_fast():
    inputs = block()
    assert inputs["G100"][1]["slot_us"] == 0
    assert inputs["H100"][1]["slot_us"] == 240000
    for k, v in inputs.items():
        lab.validate(k, v, owners=True)
        if k.startswith("H"):
            with pytest.raises(ValueError):
                lab.validate(k, v)
    with pytest.raises(ValueError):
        original._check(cohort())


@pytest.mark.parametrize("arm", ["G110", "G111", "G011", "H110", "H111"])
def test_disable_only_the_wait_named_in_the_comparison(arm):
    inputs = block()
    controls = study.controls(inputs, arm)
    for name, target in {
        "short_refusal": arm[:2] + "0" + arm[3],
        "short_other": arm[:3] + "0",
        "short_both": arm[:2] + "00",
    }.items():
        assert controls[name] is inputs[target]


@pytest.mark.parametrize(
    "bad", ["orders", "missing", "swapped", "hidden", "expired", "combined", "revision", "version"]
)
def test_inconsistent_wave_inventory_is_rejected_before_comparison(bad):
    data = cohort()
    inputs = data["trials"][0]
    if bad == "orders":
        data["orders"] -= 4
    elif bad == "missing":
        del inputs["H010"]
    elif bad == "swapped":
        inputs["H100"] = inputs["G100"]
    elif bad == "hidden":
        inputs["H111"][0]["cause"] = "holder"
    elif bad == "expired":
        inputs["H110"][0]["status"] = 200
    elif bad == "combined":
        inputs["H101"][2]["total_us"] = 480000
    elif bad == "revision":
        data["revision"] = "unverified"
    else:
        data["version"] = 1
    with pytest.raises(ValueError):
        study.compare(data)
