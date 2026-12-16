"""Exhaustive oracle for same-snapshot, same-SKU cache replacements."""

from itertools import product

import pytest

from triage.cart_write_review import review


def worlds(attempts):
    # By symmetry number the target first. Every writer prepared its value
    # before any write took effect, even when multiple replacements succeed.
    for writes in product((False, True), repeat=attempts):
        quantity = 7
        for committed in writes:
            if committed:
                quantity = 7 + 3
        yield quantity, sum(writes), writes[0]


@pytest.mark.parametrize("attempts", range(1, 6))
def test_exactly_the_attributions_shared_by_all_compatible_assignments(attempts):
    possible = list(worlds(attempts))
    for observed, total, matched, reported in product(
        (7, 10), (None, *range(attempts + 1)), (False, True), (None, 0, 1)
    ):
        compatible = {
            target
            for final, count, target in possible
            if final == observed
            and (total is None or count == total)
            and (not matched or reported is None or int(target) == reported)
        }
        inputs = {
            "complete": True,
            "attempts": attempts,
            "initial": 7,
            "added": 3,
            "observed": observed,
            "commits": total,
            "matched": matched,
            "target_commits": reported,
        }
        result = review(**inputs)
        assert result["net_delta"] == observed - 7
        if len(compatible) == 1:
            (truth,) = compatible
            assert result["target_committed"] is truth, inputs
            assert result["next_check"] is None
            if matched and reported is not None:
                assert result["basis"] == "matched_commit"
            else:
                assert result["basis"] == ("isolated_readback" if total is None else "complete_counts")
        else:
            assert result["target_committed"] is None and result["basis"] is None, inputs
            assert result["next_check"] == ("matched_commit" if compatible else "verify_snapshot"), inputs


def read(**changes):
    facts = {"complete": True, "attempts": 2, "initial": 0, "added": 2, "observed": 2, "commits": 1}
    return review(**{**facts, **changes})


@pytest.mark.parametrize("flag", [False, None, 1, 1.0, "true"])
def test_incomplete_coverage_blocks_even_a_matching_target_and_total(flag):
    assert read(complete=flag, commits=2, matched=True, target_commits=1) == {
        "target_committed": None,
        "net_delta": None,
        "basis": None,
        "next_check": "coverage",
    }
    for claimed in (0, 1):
        assert read(matched=flag, target_commits=claimed) == read()
    assert read()["target_committed"] is None


@pytest.mark.parametrize("key", ["attempts", "initial", "added", "observed"])
def test_quantities_require_exact_nonnegative_integers(key):
    for bad in (False, True, 0.0, 2.0, -1, "2", None, [], {}):
        result = read(**{key: bad})
        assert result["next_check"] == "quantities" and result["net_delta"] is None
        assert result["target_committed"] is None and result["basis"] is None
    if key in ("attempts", "added"):
        assert read(**{key: 0})["next_check"] == "quantities"


@pytest.mark.parametrize("key", ["commits", "target_commits"])
def test_invalid_counts_cannot_be_used_or_silently_discarded(key):
    for bad in (False, True, 1.0, -1, "1", [], {}, 3 if key == "commits" else 2):
        result = read(matched=True, **{key: bad})
        assert result["next_check"] == "verify_snapshot"
        assert result["target_committed"] is None and result["basis"] is None


@pytest.mark.parametrize("observed", [4, 6, 9])
def test_decrease_partial_increment_or_summed_writes_contradict_shared_snapshot(observed):
    result = read(initial=5, observed=observed, commits=2, matched=True, target_commits=1)
    assert result["net_delta"] == observed - 5
    assert result["next_check"] == "verify_snapshot"
    assert result["target_committed"] is None and result["basis"] is None
