"""Paired comparisons must be observable on the same interventions. No SDK, live service or payment."""

import copy
import json

import pytest
from test_cart_evidence import batch

from experiments.business import cart_commit as comparison
from experiments.business import cart_race as race


def fixture():
    # Independent consequences of *successful* intervention. The order is already fixed in all affected cases.
    data = {"checks": list(comparison.CHECKS), "manual_clear": 4, "trials": {}}
    baseline = batch()
    for policy in ("baseline", "add", "subtract", "both"):
        run = copy.deepcopy(baseline)
        data["trials"][policy] = run
        for sample in run["samples"]:
            case = sample["case"]
            repair_add = case in ("ACDEB", "CADEB", "CADBE", "ACDBE") and policy in {"add", "both"}
            repair_clear = case in ("ACBDE", "CABDE") and policy in {"subtract", "both"}
            if not (repair_add or repair_clear):
                continue
            delta = sample["http"]["added"][1]
            changed = ("add" if repair_add else "empty", "write")
            for event in sample["cache"][4:]:
                if (event["op"], event["action"]) == changed or event["version"] == 3:
                    event.update(quantity=delta, lines=1)
            if repair_clear or sample["pages"][1]:
                sample["pages"][1] = delta
                sample["rpc"][7]["lines"] = 1
            sample["pages"][-1] = delta
            sample["rpc"][-1]["lines"] = 1
    return data


def test_two_single_changes_have_disjoint_effects_and_no_regressions():
    results = fixture()
    results["trials"]["add"]["samples"].reverse()
    counts, examples, effects = comparison.compare(results)
    assert [counts[m]["balanced"] for m in comparison.MODES] == [18, 30, 24, 36]
    assert all(not stats["regressed"] for stats in counts.values())
    assert counts["both"]["corrected"] == 18
    assert examples["ACDEB"] == {"baseline": 3, "add": 1, "subtract": 3, "both": 1}
    assert examples["CABDE"] == {"baseline": 0, "add": 0, "subtract": 1, "both": 1}
    assert effects == {
        ("stale_add_write", ("add",)): 12,
        ("cleared_after_order_read", ("subtract",)): 6,
    }


def test_input_discrepancies_never_silently_count_as_a_fix():
    data = fixture()
    for mutation in (
        lambda value: value["trials"].pop("baseline"),
        lambda value: value["trials"]["add"]["samples"].pop(),
        lambda value: value["trials"]["both"]["samples"][0]["http"].update(added=[3, 1]),
        lambda value: value["trials"]["subtract"]["samples"][1].update(paid_units=9),
        lambda value: value["trials"]["both"]["samples"][0]["cache"][0].update(quantity=False),
        lambda value: value["trials"]["both"]["samples"][0]["rpc"][0].update(lines=False),
        lambda value: value["trials"]["both"]["samples"][0].update(extra="private"),
        lambda value: value.update(manual_clear=3),
        lambda value: value["checks"].pop(),
    ):
        changed = copy.deepcopy(data)
        mutation(changed)
        assert not comparison._same(changed, data)
        with pytest.raises(ValueError):
            comparison.compare(changed)
    with pytest.raises(ValueError):
        race._model("CABDE", 2, 1, "unregistered")


def test_manual_clear_does_not_start_outside_loopback():
    with pytest.raises(ValueError, match="loopback"):
        comparison._manual_clear("http://frontend.boutique.svc.cluster.local")


def test_cli_checks_all_data_and_refuses_to_reuse_an_output_dir(tmp_path, monkeypatch):
    calls = []

    def review(source):
        calls.append(source)
        return fixture()

    monkeypatch.setattr(comparison, "verify", review)
    out = tmp_path / "reports"
    args = ["--source", str(tmp_path), "--out", str(out)]
    comparison.main(args)
    record = json.loads((out / "orders.json").read_bytes())
    assert comparison.markdown(record) == (out / "comparison.md").read_text(encoding="utf8")
    with pytest.raises(FileExistsError):
        comparison.main(args)
    assert calls == [tmp_path]
