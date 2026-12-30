"""A correct full report and a complete list are distinct public outcomes."""

import pytest

from scripts import grade_coverage as s


def test_separate_path_from_own_entry_and_body():
    names = ["frontend", "cartservice"]
    r = {"root_causes": [{"object": "frontend -> cartservice", "cause": "queue"}]}
    x = s.coverage(s.h.encode(r), names)
    assert x["any"] == 2 and x["single"] == 0
    item = {"object": "frontend", "cause": "cartservice"}
    r["root_causes"] = [item, item]
    y = s.coverage(s.h.encode(r), names)
    assert y["any"] == y["single"] == 1
    with pytest.raises(ValueError):
        s.coverage(s.h.encode(r), ["frontend", "frontend"])


def test_parser_missing_is_not_an_empty_list():
    empty = s.coverage('{"root_causes":[]}', ["frontend"])
    invalid = s.coverage('{"root_causes":[{}]}', ["frontend"])
    assert invalid["status"] == "invalid_claims" and invalid["any"] is None
    assert empty["status"] == "complete" and empty["any"] == 0
    assert s.qualifies({**invalid, "v4": True}, "v4")
    assert not s.qualifies({**invalid, "v4": True}, "readable")


def test_only_automatic_moves_accepted():
    row = {
        "items": {"2": ["whatever", "auto"], "3": ["real", "unproposed"]},
        "manual": False,
    }
    assert s.automatic({"a": row}, ["a", "b"]) == {"a": (2,), "b": ()}
    with pytest.raises(ValueError):
        s.automatic({"a": {**row, "manual": True}}, ["a"])


def test_coverage_and_grade_must_both_be_checked():
    data = s.check()
    panel = data["summary"]
    assert panel["original"]["status"] == {
        "complete": 79,
        "nonfinal": 2,
        "malformed": 3,
    }
    assert panel["original"]["single"] == 88
    assert panel["original"]["ambiguous"] == ["FV07-r2"]
    for trial, expected in zip(panel["trials"], [43, 44], strict=True):
        assert trial["guard"]["counts"]["all"]["single"] == [
            41,
            expected,
            expected - 41,
            0,
        ]
        assert trial["guard"]["counts"]["eligible"]["single"] == [
            5,
            expected - 36,
            expected - 41,
            0,
        ]
        assert trial["guard"]["counts"]["formal"]["single"] == [11, 11, 0, 0]
        assert trial["guard"]["true_removed"] == []
        for a in ("scope", "repeat"):
            assert trial[a]["true_removed"] == ["FL08-r3"]
            assert not trial[a]["still_complete"] and not trial[a]["already_missing"]
