import pytest

from scripts.source_disagreement import summarize, verified


def test_abstain_on_unmapped_tied_or_truncated_top():
    u = summarize([(None, 9), ("b", 8)])
    assert u["pick"] is None and u["reason"] == "unmapped"
    t = summarize([("a", 9), ("b", 9), ("a", 1)])
    assert t["pick"] is None and t["reason"] == "tie" and t["second"] is None
    assert summarize([("a", 3)] * 20)["reason"] == "truncated"


def test_first_other_service_differs_from_runner_up():
    x = summarize([("a", 10), ("a", 10), (None, 8), ("b", 5)])
    assert x["pick"] == "a" and x["second"] == 0 and x["other"] == 0.5
    assert summarize([("a", 10), ("b", 0)])["second"] is None
    with pytest.raises(ValueError):
        summarize([("a", 7), ("b", 10)])


def test_rankings_are_previously_available_or_explicit_recomputations():
    items = verified()
    assert len(items) == 90
    for record in items.values():
        assert set(record) == {"raw", "std", "drop", "top", "duo"}
        assert record["raw"]["original"] == record["raw"]["best"]
        assert len(record["top"]["requests"]) == 2
        assert len(record["duo"]["requests"]) in (0, 2)
