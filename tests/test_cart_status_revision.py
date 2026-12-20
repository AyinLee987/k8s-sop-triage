"""Scoring must distinguish evidence obtained later from self-correction."""

from collections import Counter
from copy import deepcopy

import pytest

from scripts import cart_status_revision as study
from triage import holmes_io


def test_block_isolation_and_matching():
    assert len(study.assignment()) == 12
    names = [name for block in study.BLOCKS for name in block]
    assert len(names) == len(set(names)) == 12
    for block in study.BLOCKS:
        assert len({k.rsplit("_", 1)[0] for k in block}) == len(block)
    assert Counter(arm for i, arm in study.assignment().values()) == {"counts": 6, "references": 6}
    assert sum(name.startswith("twin_") for name in names) == 8


def test_repaired_requires_a_wrong_first_decision():
    case = "twin_expanded_0"
    right = [2, 1, 500]
    fixed = study.score(case, "references", None, {"at": 0, "report": right})
    assert fixed["newly_resolved"] and fixed["grounded_report"] and not fixed["repaired"]
    lucky = study.score(case, "references", right, {"at": 1, "report": right})
    assert lucky["initial_error"] and lucky["repaired"] and lucky["localized"]
    unsupported = study.score(case, "counts", None, {"at": 0, "report": right})
    assert unsupported["unsupported"] and unsupported["regressed"] and not unsupported["grounded_report"]
    kept = study.score(case, "counts", None, {"at": 1, "report": None})
    assert kept["rightly_withheld"] and kept["false_alarm"] and not kept["unused"]
    refused = study.score(case, "references", None, {"at": 0, "report": None})
    assert refused["unused"] and refused["regressed"]


def test_status_and_placement_are_separate_steps():
    for draft, step in (([1, 1, 302], 2), ([2, 1, 302], 1), ([2, 1, 500], 1), (None, 1)):
        result = study.score("already", "counts", draft, {"at": step, "report": [1, 1, 500]})
        assert result["localized"] and result["repaired"]
    assert study.expected("stable", "counts") == [2, 1, 302]
    assert study.expected("replaced", "references") is None


@pytest.mark.parametrize(
    "item",
    [
        {"at": True, "report": None},
        {"at": 2, "report": [1, True, 500]},
        {"at": 1, "report": [1, 1, "302"]},
        {"at": 2, "report": [2, 0, 500]},
        {"at": 0, "report": None, "reason": "unscored"},
    ],
)
def test_strict_response(item):
    with pytest.raises(ValueError):
        study.score("already", "references", None, item)


def test_frozen_numeric_fields_and_integrity(monkeypatch):
    sample = holmes_io.parse_object(study.SAMPLE.read_bytes())
    stamps = {row["id"]: row["digest"] for row in sample["runs"]}
    assert stamps.keys() == study.assignment().keys()
    monkeypatch.setattr(study, "stamp", lambda _, key: stamps[key])
    result = study.summarize({}, sample)
    for arm, n in zip(study.ARMS, (2, 10), strict=True):
        all_rows = result[arm]["all"]
        assert all_rows["tasks"] == all_rows["decision_correct"] == 12
        assert all_rows["grounded_report"] == n
        assert not any(all_rows[k] for k in ("unsupported", "initial_error", "false_alarm", "repaired"))
        assert result[arm]["controls"]["rightly_withheld"] == 2
    for edit in ("digest", "duplicate", "model", "effort"):
        changed = deepcopy(sample)
        if edit == "duplicate":
            changed["runs"][1] = changed["runs"][0]
        elif edit == "digest":
            changed["runs"][0]["digest"] += "!"
        else:
            changed[edit] = "other"
        with pytest.raises(ValueError):
            study.summarize({}, changed)


def test_pinned_model_sources_checked_before_execution(monkeypatch):
    from hashlib import sha256

    from scripts import cart_model_boundary as pinned

    blob = b"invalid input"
    with pytest.raises(ValueError):
        pinned._load(blob, blob)
    monkeypatch.setattr(pinned, "_LLM", sha256(blob).hexdigest())
    with pytest.raises(ValueError):
        pinned._load(blob, blob)
