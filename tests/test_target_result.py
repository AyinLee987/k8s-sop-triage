import pytest

from scripts import target_result as r


def example():
    labels = {k: {"service": "one", "fault": "cpu"} for k in "abc"}
    rows = {
        k: {arm: {"service": "one", "dispatch": "send"} for arm in r.cost.ARMS}
        for k in labels
    }
    data = {}
    for k, target, maximum, indices in (
        ("a", "two", "one", [1]),
        ("b", None, "one", [0]),
        ("c", "one", None, []),
    ):
        choices = dict.fromkeys(r.RULES)
        choices.update(emitter="one", operation=target, increase=maximum)
        data[k] = {
            "choices": choices,
            "gate": False,
            "max_indices": indices,
            "relation": {"a": "different", "b": "unmapped", "c": "same"}[k],
            "exposed": [] if k == "b" else ["one"],
        }
    return data, labels, rows


def test_dropped_correct_answer_does_not_count_as_explicit_error():
    result = r.analyze(*example())
    pair = result["comparisons"]["all"]["emitter__operation"]
    assert pair["all"] == {"n": 3, "E": 3, "F": 1}
    assert pair["both"] == {"n": 2, "E": 2, "F": 1}
    assert pair["dropped"] == ["b"] and pair["broken"] == ["a"]
    assert result["slices"]["gate"]["n"] == 0
    assert result["slices"]["exposed/False"]["n"] == 1
    assert result["replacements"]["operation"]["total"]["hits"] == 8


def test_maximum_not_first_and_changed_target_are_separate():
    data, labels, _rows = example()
    data["b"]["max_indices"] = [4]
    keys = r.split_keys(data, labels)
    assert keys["target_changed"] == {"a"}
    assert keys["max_excludes_first"] == {"a", "b"}
    data["a"]["max_indices"] = [0, 1]
    assert r.split_keys(data, labels)["max_excludes_first"] == {"b"}


def test_all_tickets_and_all_controls_required():
    data, labels, rows = example()
    with pytest.raises(ValueError):
        r.analyze(data, labels, {"a": rows["a"]})
    data["c"]["choices"].pop("increase")
    with pytest.raises(ValueError):
        r.analyze(data, labels, rows)


def test_tallies_match_registered_picks_and_sealed_drafts():
    obj = r.verified()
    assert obj["slices"]["all"]["n"] == 90
    assert obj["slices"]["relation/different"]["n"] == 61
    assert obj["slices"]["exposed/True"]["n"] == 90
    cost = obj["replacements"]["operation"]
    assert cost["total"]["original_hits"] == 341
    assert cost["total"]["hits"] == 289
    assert cost["unique"]["gain"] == ["q014", "q049"]
    assert len(cost["unique"]["loss"]) == 15
    assert not any(c["advance"] for c in obj["replacements"].values())
