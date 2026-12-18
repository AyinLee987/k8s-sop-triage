"""Detect an incorrect insertion, stale note, or unrelated change in the simulated input."""

from copy import deepcopy

import pytest
from test_decision_filters import _messages, _origin
from test_decision_status import sample
from test_drift_prompt import _read, _session

from scripts import drift_prompt_replay as lab
from triage import decision_drift


def _case():
    pages = [sample(), _origin(), sample("unreadable")]
    actor, history = _session(*pages)
    draft = _read(actor, history)
    numbers = {req["id"]: n for n, req in enumerate(history[0]["tool_calls"], 1)}
    report = decision_drift.locate(_messages(*pages, batch=3), compacted=False)
    return history, draft, numbers, report


def test_append_exactly_two_notes_with_a_reversed_batch_and_unrelated_sibling():
    history, draft, numbers, report = _case()
    plan = lab._plan(report)
    assert list(plan) == [2]
    out = lab._verify_input(history, draft, numbers, plan[2])
    assert [(r["issued"], r["kind"]) for r in out] == [(1, "status"), (2, "filter")]
    assert sum(r["added_bytes"] for r in out) == sum(
        len(new["content"].encode()) - len(old["content"].encode())
        for new, old in zip(draft[1:], history[1:], strict=True)
    )
    assert lab._verify_input(history, history, numbers, {}) == []


@pytest.mark.parametrize("key", ["turn", "issued", "visible_from", "ghost", "tie", "duplicate"])
def test_bad_coordinates_are_never_part_of_the_proof(key):
    *_, report = _case()
    row = report["status_pages"][0]
    if key == "ghost":
        row["visible_from"] = 3
    elif key == "tie":
        row["issued"] = 2
    elif key == "duplicate":
        report["status_pages"].append(deepcopy(row))
    else:
        row[key] = float(row[key])
    with pytest.raises(ValueError):
        lab._plan(report)


@pytest.mark.parametrize(
    "what", ["stale", "cached", "header", "order", "extra", "prefix", "removed", "size", "other_id"]
)
def test_changed_input_cannot_pass_by_replaying_the_original_completion(what):
    original, actual, numbers, report = _case()
    expected = lab._plan(report)[2]
    if what == "stale":
        expected = {}
    elif what == "cached":
        actual[-1]["token_count"] = original[-1]["token_count"]
    elif what == "header":
        actual[-1]["content"] = actual[-1]["content"][1:]
    elif what == "order":
        actual[-1], actual[-2] = actual[-2], actual[-1]
    elif what == "extra":
        actual[1]["content"] += "added"
    elif what == "prefix":
        actual[0]["token_count"] = True
    elif what == "removed":
        actual[-1] = deepcopy(original[-1])
    elif what == "size":
        actual.pop()
    else:
        actual[-1]["tool_call_id"] = actual[-2]["tool_call_id"]
    with pytest.raises(ValueError):
        lab._verify_input(original, actual, numbers, expected)
