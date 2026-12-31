from scripts import dispatch_changes as d
from triage import dispatch_delta


def analyze(old, new, declared, truth):
    delta = dispatch_delta.compare(old, new, declared)
    return d.evaluate(old, new, delta, truth)


def row(kind="network", action="dispatch"):
    return {"service": "adservice", "mechanism": kind, "action": action, "page": 1}


def test_no_same_case_credit_across_different_transitions():
    truth = {"adservice": "network"}
    lost = analyze([row()], [], [1], truth)
    correction = analyze([row("app")], [row()], [], truth)
    records = {("X", "B", 1): lost, ("X", "A", 1): correction}
    policy = d.detector(records, "mismatch")
    assert policy["missed"] == 1 and not policy["matched_sites"]
    assert policy["corrected"] == 1 and not policy["advance"]
    assert d.detector(records, "all")["matches"] == 1


def test_deleting_watch_only_is_not_a_loss():
    item = analyze([row("unknown", "watch")], [], [], {"adservice": "app"})
    assert not item["lost"] and item["status"] == {"adservice": "absent"}
    assert d.status([row("cpu", "watch")], {"adservice": "cpu"}) == {
        "adservice": "watch"
    }
    assert d.status([row()], {"adservice": "cpu"}) == {"adservice": "wrong"}


def test_correct_removal_and_lost_are_disjoint():
    item = analyze([row()], [], [], {"adservice": "network"})
    harmless = analyze([row()], [], [], {"cartservice": "network"})
    assert item["lost"] == [1] and harmless["dropped_wrong"] == [1]
    policy = d.detector(
        {("X", "B", 1): item, ("Y", "B", 1): item, ("Z", "A", 1): harmless}, "mismatch"
    )
    assert len(policy["matched_sites"]) == 2 and not policy["advance"]
    assert policy["random_expected"] == 2


def test_unknown_label_must_not_be_relabelled_as_other():
    import pytest

    assert d.fold_classes({"S": {"a": "config"}}) == {"S": {"a": "other"}}
    with pytest.raises(ValueError):
        d.fold_classes({"S": {"a": "disk"}})


def test_replay_no_actual_withdrawals():
    data = d.verified()
    assert data["valid"] == 41 and data["opportunities"] == 6
    assert data["issues"] == {"events": 2}
    assert data["changes"] == {"missing": 0, "spurious": 0}
    assert not data["policy"]["mismatch"]["advance"]
    assert data["unsupported_exact_keys"] == ["FL05", "FL06"]
    assert [row["exact"] for row in data["paired_broad"].values()] == [2, 3, 6]
    assert [row["exact"] for row in data["paired_without_config"].values()] == [1, 2, 3]
    assert [row["exact"] for row in data["unadjusted_literal_only"].values()] == [
        1,
        2,
        3,
    ]
    assert len(data["other_for_config"]["B"]) == 3
    for arm in data["paired_broad"].values():
        assert arm["cpu"]["watch"] == 5 and arm["cpu"]["absent"] == 2
        assert arm["n"] == 20 and arm["cpu"]["right"] == 0
