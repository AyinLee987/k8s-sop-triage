"""Only the original draft prefix can suggest a target workload."""

from fractions import Fraction

import pytest

from scripts import priority_target as a


def test_all_siblings_but_no_future_requests(monkeypatch):
    monkeypatch.setattr(a, "target", lambda r: r["object"])

    def history():
        yield {"role": "assistant", "tool_calls": [{"object": "aa"}, {"object": "bb"}]}
        yield {"role": "tool"}
        yield {"role": "assistant", "tool_calls": [{"object": "bb"}, {"object": "cc"}]}
        raise AssertionError("future draft")

    assert a.choose(history(), [3]) == (["aa", "bb", "cc"], ["bb"])
    with pytest.raises(ValueError):
        a.choose(history(), [1, 3])


def test_chance_is_uniform_without_replacement_and_includes_missing_targets():
    assert a.chance(8, 2, 2) == Fraction(13, 28)
    assert a.chance(0, 0, 0) == a.chance(4, 1, 0) == 0
    assert a.chance(2, 1, 2) == 1


def test_unknown_target_and_extra_cannot_be_mistaken_for_a_miss():
    previous = {"pass": False, "exact": True, "broad": "none"}
    row = a.evaluate(
        ["one"],
        [],
        {"correct": {"one"}, "location": set(), "mechanism": set()},
        previous,
    )
    assert (
        row["issue"] == "extra_only" and not row["missed"] and row["chance"] == [0, 1]
    )
    row = a.evaluate(
        ["one", "two"],
        ["two"],
        {"correct": {"two"}, "location": set(), "mechanism": {"one"}},
        previous,
    )
    assert row["first"] and not row["missed"] and row["right_target"]


def test_primary_split_and_all_case_sensitivity():
    rows = a.verified()
    subset = [
        r
        for r in rows["cases"].values()
        if r["issue"] in ("location", "mechanism") and r["exact"]
    ]
    assert len(subset) == 9 and sum(r["selected"] > 0 for r in subset) == 8
    assert rows["primary"]["matched"] == 0 and rows["primary"]["in_pool"] == 8
    assert rows["without_fv01"]["n"] == 13
    assert len(rows["cases"]) == 42
