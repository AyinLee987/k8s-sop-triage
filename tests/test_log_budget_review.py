"""No solution or advance notice of the intervention in the first two rounds."""

import hashlib
import itertools
from collections import Counter

import pytest
from test_log_rotation_repro import _api

from scripts import log_budget_review as experiment


def test_prompts_protect_the_original_and_share_the_same_question(monkeypatch):
    source = {"initial": "synthetic", "decision": experiment.trial.DECIDE, "review": experiment.trial.REVIEW}
    monkeypatch.setattr(experiment.trial, "run", lambda _: source)
    with pytest.raises(ValueError):
        experiment.materials(None)
    monkeypatch.setitem(experiment.replay._DIGEST, "initial", hashlib.sha256(b"synthetic").hexdigest())
    result = experiment.materials(None)
    assert result["initial"] == "synthetic" and result["decision"] == source["decision"]
    assert result["C"] == source["review"]
    extra, rest = result["S"].split("\n\n")
    assert rest == result["C"] and "Matched" in extra and "Display" in extra
    assert not any(c.isdigit() or c == "#" for c in extra)
    assert not any(pod in extra for pod in experiment.trial._CASES)


@pytest.mark.parametrize("bad", ["K", "KKKKKY", "BBBBBBX"])
def test_labels_are_complete_and_frozen(bad):
    authors = experiment.AUTHORS + ("extra",)
    with pytest.raises(ValueError):
        experiment.assign(dict(zip(authors, bad, strict=False)))


def test_balanced_groups_and_input_order_independence():
    names = experiment.AUTHORS
    for labels in itertools.product(experiment.STRATA, repeat=6):
        by_author = dict(zip(names, labels, strict=True))
        result = experiment.assign(by_author)
        assert Counter(result.values()) == {"C": 3, "S": 3}
        for kind in experiment.STRATA:
            arms = Counter(result[k] for k in names if by_author[k] == kind)
            assert abs(arms["S"] - arms["C"]) <= 1
        assert 1 <= sum(result[k] == "S" for k in names[:3]) <= 2
    assert result == experiment.assign(dict(reversed(list(by_author.items()))))


def test_replay_separates_rule_reversals_from_evidence():
    calls = []
    rows = experiment.outcomes(_api(calls))
    assert len(calls) == 4  # Two distinct exports, each checked against its own initial read.
    assert "".join(rows[k]["group"] for k in experiment.AUTHORS) == "CSCCSS"
    for group, expected in [
        ("C", [(True, False), (True, True), (False, True)]),
        ("S", [(True, True), (False, True), (True, True)]),
    ]:
        selected = [rows[k] for k in experiment.AUTHORS if rows[k]["group"] == group]
        assert [(row["before"]["priority"], row["after"]["priority"]) for row in selected] == expected
        for row in selected:
            for key in ("before", "after"):
                page = row[key]
                assert page["proves"] != page["priority"]
                assert page["shown"] <= page["limit"] <= 100
    assert rows["U1"]["after"]["issued"] == 4
    assert rows["U1"]["after"]["limit"] == 91
    assert rows["U1"]["before"]["slow"] == 83
    assert rows["U1"]["after"]["slow"] == 79
