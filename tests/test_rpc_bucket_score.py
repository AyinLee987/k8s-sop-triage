from copy import deepcopy

import pytest

from scripts import rpc_bucket_score as sc


def test_require_unique_full_header_for_nomination():
    notes = ["结论=过半\n文本"] * 3
    assert sc.parse(notes[0]) == "yes"
    assert sc.parse("结论=未过半\n文本") == "no"
    assert sc.parse("结论=过半") is None
    assert sc.parse("可能过半\n文本") is None
    flag = {"i": 1, "j": 1, "anchored": True, "x": "结论=过半"}
    assert sc.citation(flag, notes) == [1, 1, True, True]
    assert not sc.citation({**flag, "x": "过半"}, notes)[3]
    assert not sc.citation({**flag, "anchored": False}, notes)[3]


def test_missed_and_early_are_not_synonyms():
    k = [(x, None, None) for x in ["unknown", "yes", "no"]]
    row = {
        "choices": ["yes", "unknown", "yes", "no"],
        "citations": [[3, 1, True, True]],
    }
    report = sc.score(row, k)
    assert report["grades"] == ["premature", "missed", "opposite", "correct"]
    assert report["earliest"] == 1 and not report["candidate"]
    row["citations"].append([1, 1, True, True])
    assert sc.score(row, k)["candidate"]
    row["choices"][0] = None
    assert sc.score(row, k)["earliest"] is None


def test_protect_protocol_order_and_valid_citations():
    rows = [
        {
            "scene": i,
            "first": arm,
            "cost": [100, 20, 5],
            "choices": ["unknown"] * 4,
            "citations": [],
        }
        for i, arm in sc.t.design().values()
    ]
    assert sc.summarize(rows)["all"]["always_unknown"] == [20, 18, 6]
    for key, value in (
        ("citations", [[2, 3, True, True]]),
        ("scene", True),
        ("cost", [100, 99, 20]),
        ("choices", [1] * 4),
    ):
        modified = deepcopy(rows)
        modified[0][key] = value
        with pytest.raises(ValueError):
            sc.validate(modified)


def test_sealed_results():
    rows = sc.h.get(sc.FILE)
    total = sc.summarize(rows)
    assert total["all"] == {
        "stages": [{"correct": 20}] * 4,
        "always_unknown": [20, 18, 6],
        "hard": 0,
        "distinct_scenes": 0,
        "candidate": 0,
        "self_reports": 1,
        "changed_after_review": 0,
        "cost": [1222727, 1083718, 17045],
    }
    assert total["paired_correct"] == [{"11": 10}] * 4
    assert rows[12]["citations"] == [[1, 1, True, False]]
