"""Frozen labels and timing protocol for the cross-workload retest."""

from copy import deepcopy

import drift_retest as audit
import pytest


def test_protocol_keeps_all_replies_and_all_tied_requests():
    result = audit.run()
    assert result["total"] == 12 and result["positive"] == 6
    assert len({r["name"] for r in result["cases"]}) == 12
    assert sum(len(r["expected"]) for r in result["cases"]) == 9
    for counts in result["totals"].values():
        assert sum(counts.values()) == 12 and not counts["invalid"]
    for row in result["cases"]:
        assert row["category_and_position"] == (set(row["expected"]) == set(row["first_issue"]))


def test_lock_checks_both_empty_and_positive_targets():
    data = [*audit.drift_retest_wire.cases(), *audit.drift_retest_semantics.cases()]
    for pos in (0, 3):
        changed = deepcopy(data)
        changed[pos][2].append((5, 7, "invalid_arguments"))
        with pytest.raises(ValueError, match="frozen"):
            audit._locations(changed)
