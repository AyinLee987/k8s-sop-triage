from copy import deepcopy
from itertools import combinations

import pytest

from scripts import ticket_transfer_result as r


def test_recompute_changes_and_decision_counts():
    result = r.verified()
    decisions, usage = r.run.verified()
    assert set(decisions) == set(result["labels"])
    assert usage["n"] == 36
    assert usage["valid"] == 36 - sum(
        v["missing"] for v in result["score"]["arms"].values()
    )
    for k, case in result["score"]["cases"].items():
        for key, mark in decisions[k].items():
            if not mark:
                assert case[key]["state"] == "missing"
            else:
                prefix = (
                    "right"
                    if result["labels"][k]["service"] == mark["service"]
                    else "wrong"
                )
                assert case[key] == {
                    "service": mark["service"],
                    "state": prefix + "_" + mark["dispatch"],
                }
        assert (k in result["score"]["policies"]["first_diff"]["selected"]) == (
            decisions[k]["first"] is not None
            and case["first"]["service"] != case["trace"]
        )


def test_invalid_registration_and_metadata():
    data = r.h.get(r.run.DOC)
    data["first"]["seal"]["effort"] = "medium"
    with pytest.raises(ValueError):
        r.run.decode(data)
    bad = deepcopy(r.verified()["labels"])
    bad["t002"]["file"] = "unexpected"
    with pytest.raises(ValueError):
        r.report(bad)


def test_all_equal_budget_samples():
    packet = r.h.get(r.run.DOC)
    results = r.verified()
    decisions = {}
    for stage in ("first", "review"):
        part = packet[stage]
        for j, key in part["jobs"].items():
            case, branch = key[0], key[1] if len(key) == 2 else "first"
            target = results["labels"][case]["service"]
            m = part["records"][j]["marks"]
            decisions[case, branch] = (
                bool(m and m["service"] == target),
                bool(m and m["dispatch"] == "send" and m["service"] == target),
                bool(m and m["dispatch"] == "send" and m["service"] != target),
                bool(m and m["dispatch"] == "hold"),
                m is None,
            )
    tickets = results["labels"].keys()
    fields = ["hit", "right_send", "wrong_send", "hold", "missing"]
    for rule in ("first_diff", "metric_diff"):
        policy = results["score"]["policies"][rule]
        totals = []
        for use in combinations(tickets, policy["budget"]):
            votes = [decisions[k, "extra" if k in use else "first"] for k in tickets]
            totals.append([sum(column) for column in zip(*votes, strict=True)])
        for j, field in enumerate(fields):
            mean = sum(x[j] for x in totals) / len(totals)
            assert mean == pytest.approx(policy["random"][field])


def test_page_matches_locked_data():
    page = r.t.DOC.with_suffix(".html").read_text(encoding="utf8")
    assert r.render() == page
    assert "__DATA__" not in page
    assert len(r.payload()) == 12
    assert not any(
        s in page
        for s in ("cases.parquet", "re2tt_", "root_cause_service", "inject_time")
    )
