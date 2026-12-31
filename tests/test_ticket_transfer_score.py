"""Synthetic R386 dispatches. No archives, model calls or external datasets."""

import json
from copy import deepcopy
from itertools import combinations

import pytest

from scripts.ticket_transfer_score import score


def mark(service="a", dispatch="send"):
    if service is None:
        return None
    return {"service": service, "dispatch": dispatch, "evidence": "private note"}


def votes(first, plain, extra):
    return {"first": first, "plain": plain, "extra": extra}


def sample(n=11):
    pages, labels, answers = {}, {}, {}
    for i in range(12):
        k = f"k{i:02d}"
        pages[k] = {
            "services": ["a", "b", "c"],
            "eligible": i < n,
            "metrics": [{"name": "a-db_cpu_x", "score": 4.5}] if i < n else [],
            "trace": [{"service": "a"}] if i < n else [],
        }
        labels[k] = {"service": "a", "fault": "queue"}
        if i < n:
            answers[k] = votes(mark(), mark(), mark())
    return pages, answers, labels


def test_dispatch_reversals_and_service_only_changes():
    pages, answers, labels = sample()
    answers["k00"] = votes(mark("b"), mark("c"), mark())
    answers["k01"] = votes(mark("b"), mark(), mark())
    answers["k02"] = votes(mark(), mark(), mark("c"))
    answers["k03"] = votes(mark("a", "hold"), mark(), mark("b"))
    answers["k04"] = votes(mark("b"), mark("b"), mark("a", "hold"))
    answers["k05"] = votes(mark("b", "hold"), mark("b"), mark("b"))
    answers["k06"] = votes(mark(), None, mark("c"))
    answers["k07"] = votes(mark("b"), mark("b"), None)
    answers["k08"] = votes(None, None, None)
    original = deepcopy((pages, answers, labels))
    result = score(pages, answers, labels)
    assert original == (pages, answers, labels)
    assert result == json.loads(json.dumps(result, allow_nan=False))
    assert "private note" not in str(result)
    changes = result["changes"]
    assert changes["strict_gain"] == ["k00"]
    assert changes["strict_loss"] == ["k02"]
    assert changes["send_gain"] == ["k00", "k01"]
    assert changes["send_loss"] == ["k02", "k06"]
    assert changes["gain"] == ["k00", "k01", "k04"]
    assert changes["loss"] == ["k02", "k03", "k06"]
    assert changes["hold_to_wrong_send"] == ["k03", "k05"]
    assert changes["wrong_send_to_hold"] == ["k04"]
    assert changes["missing"] == ["k06", "k07", "k08"]
    assert result["n"] == 12 and result["eligible"] == 11
    assert result["unavailable"] == ["k11"]
    for group in [*result["arms"].values(), *result["policies"].values()]:
        assert group["hit"] + group["miss"] + group["missing"] == 11
        assert group["right_send"] + group["wrong_send"] == group["send"]
        assert group["hold"] + group["send"] + group["missing"] == 11
        assert group["right_hold"] + group["wrong_hold"] == group["hold"]


def test_advance_needs_distinct_pairs_and_no_strict_loss():
    pages, answers, labels = sample(10)
    answers["k00"] = answers["k01"] = votes(mark("b"), mark("b"), mark())
    assert not score(pages, answers, labels)["advance"]
    labels["k01"]["fault"] = "delay"
    out = score(pages, answers, labels)
    assert out["gain_types"] == [["a", "delay"], ["a", "queue"]] and out["advance"]
    answers["k02"] = votes(mark(), mark(), mark("b"))
    assert not score(pages, answers, labels)["advance"]
    del answers["k02"]
    pages["k02"]["eligible"] = False
    assert not score(pages, answers, labels)["advance"]


def test_dispatch_trigger_and_same_budget_expectation_by_enumeration():
    pages, answers, labels = sample(6)
    pages["k00"]["metrics"].append({"name": "c_usage", "score": 4.5})
    pages["k01"]["trace"][0]["service"] = "b"
    pages["k02"]["trace"][0]["service"] = "c"
    pages["k03"]["trace"][0]["service"] = "b"
    answers["k00"] = votes(mark("b", "hold"), mark("b"), mark())
    answers["k01"] = votes(mark("b"), mark("b"), mark())
    answers["k02"] = votes(None, None, None)
    answers["k03"] = votes(mark(), mark(), mark("b"))
    answers["k04"] = votes(mark("b"), mark(), None)
    labels["k05"]["service"] = "absent"
    labels["k10"]["service"] = "other"
    out = score(pages, answers, labels)
    assert out["metric_ties"] == ["k00"]
    assert out["missing_target"] == ["k05", "k10"]
    assert out["metric_first"] == {"n": 6, "hit": 5}
    assert out["trace_first"] == {"n": 6, "hit": 2}
    assert out["cases"]["k05"]["first"]["state"] == "wrong_send"
    policy = out["policies"]
    assert policy["first_diff"]["selected"] == ["k00", "k03", "k04"]
    assert policy["metric_diff"]["selected"] == ["k01", "k03"]
    assert (
        policy["metric_diff"]["strict_gain"]
        == policy["metric_diff"]["strict_loss"]
        == 1
    )
    assert policy["first_diff"]["missing"] == 2
    for arm in ("first_diff", "metric_diff"):
        choices = list(combinations(answers, policy[arm]["budget"]))
        selected = [
            [row["extra" if k in subset else "first"] for k, row in answers.items()]
            for subset in choices
        ]
        totals = [
            sum(
                int(m is not None and m["service"] == labels[k]["service"])
                for k, m in zip(answers, group, strict=True)
            )
            for group in selected
        ]
        assert policy[arm]["random"]["hit"] == sum(totals) / len(choices)
        assert policy[arm]["random"]["missing"] == sum(
            group.count(None) for group in selected
        ) / len(choices)
        for field in ("strict_gain", "strict_loss"):
            hits = sum(
                len(set(keys).intersection(out["changes"][field])) for keys in choices
            )
            assert policy[arm]["random"][field] == hits / len(choices)


def test_all_unavailable():
    result = score(*sample(0))
    assert result["eligible"] == 0 and not result["advance"]
    assert result["policies"]["metric_diff"]["random"]["hit"] == 0
    assert not result["changes"]["strict_gain"]


@pytest.mark.parametrize(
    "error",
    ["unknown", "dispatch", "no_first", "extra_answer", "label", "size", "trace"],
)
def test_wrong_labels_or_cohort_rejected(error):
    pages, answers, labels = sample()
    if error == "unknown":
        answers["k01"]["first"] = mark("absent")
    elif error == "dispatch":
        answers["k01"]["plain"] = mark("a", "unregistered")
    elif error == "no_first":
        del answers["k02"]["first"]
    elif error == "extra_answer":
        answers["k11"] = votes(None, None, None)
    elif error == "label":
        del labels["k00"]
    elif error == "size":
        del pages["k11"], labels["k11"]
    elif error == "trace":
        pages["k00"]["trace"][0]["service"] = "a-db"
    with pytest.raises(ValueError):
        score(pages, answers, labels)
