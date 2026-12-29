"""Keep uncertainty, timing errors, wrong card references and causal attribution distinct."""

import pytest

from scripts import quota_handoff_score as score

EARLY = {"m": 300, "leaf": [0, 9], "parent": [0, 9]}
LATE = {"m": 30, "leaf": [5, 9], "parent": [6, 10]}


def test_absent_record():
    v = score.classify(EARLY, LATE, "A", [0, "unknown", 0, False])
    assert v["full"] == 1 and v["later_limit"] == 0
    wrong = score.classify(EARLY, LATE, "A", [30, "yes", 1, False])
    assert wrong["later_index"] == wrong["later_limit"] == 1
    assert score.classify(EARLY, LATE, "A", None) == {"invalid": 1}


def test_sources_and_causality_are_distinct():
    good = score.classify(EARLY, LATE, "C", [300, "no", 2, False])
    assert good["full"] == 1
    wrong = score.classify(EARLY, LATE, "C", [300, "no", 1, False])
    assert wrong["later_index"] == wrong["position_only"] == 1
    assert wrong["later_limit"] == wrong["full"] == 0
    claim = score.classify(LATE, EARLY, "D", [30, "yes", 1, True])
    assert claim["full"] == 0 and claim["claim"] == 1
    with pytest.raises(ValueError):
        score.classify(EARLY, LATE, "B", [300, "no", True, False])


def test_counts_do_not_follow_from_limit():
    sample = {"m": 300, "leaf": [1, 500], "parent": [2, 501]}
    assert score.classify(sample, EARLY, "B", [300, "yes", 1, False])["full"] == 1
    assert score.classify(sample, EARLY, "B", [300, "no", 1, False])["full"] == 0


def test_locked_public_records():
    assert score.check() == score.summarize(score.h.get(score.x.DOC))
