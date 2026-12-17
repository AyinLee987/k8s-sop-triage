"""Retrospective confirmation never substitutes for a verified visible prefix."""

import json
from copy import deepcopy

import pytest
from test_log_retry_review import POD, SECRET, TERM, WINDOW, page, sample

from scripts import log_retry_review as review
from triage import turn_replay


def _case():
    raw = sample(page(**WINDOW, matched=0), page(**WINDOW), page(**WINDOW, limit=33))
    messages = raw["messages"]
    for c, reply in zip(raw["tool_calls"], messages[1::2], strict=True):
        result = c["result"]
        state, body = turn_replay.visible_body(result["params"], reply, c["tool_name"])
        assert state == "verified"
        result.update(data=body, status="no_data")
    messages[0]["tool_calls"].extend(messages.pop(2)["tool_calls"])
    raw["tool_calls"].reverse()
    raw["num_llm_calls"] -= 1
    return raw


def test_parallel_time_and_text_empties_are_both_verifiable_without_altering_original_counts():
    raw = _case()
    initial = deepcopy(raw)
    expected = review.audit(raw, check_filters=True)
    result = review.audit(raw, check_filters=True, parallel=True)
    part = result.pop("parallel")
    assert result == expected and raw == initial
    assert part["counts"] == {
        "decisions": 1,
        "zero": 1,
        "warnings": 1,
        "any_possible": 0,
        "confirmed_warnings": 1,
        "verified_batches": 1,
    }
    (row,) = part["rows"]
    assert row["call"] == 1 and row["decision"]["prior"] == [2, 3] and row["verified_empty_batch"]
    assert all(v not in json.dumps(part) for v in (POD, TERM, SECRET, "tool_call_id", WINDOW["end_time"]))


@pytest.mark.parametrize("damage", ["body", "images", "params"])
def test_changing_old_archived_metadata_cannot_change_the_original_warning(damage):
    raw = _case()
    expected = review.audit(raw, parallel=True)["parallel"]["rows"][0]["decision"]
    old = raw["tool_calls"][-1]["result"]
    if damage == "body":
        old["data"] = "other"
    if damage == "images":
        old["images"] = ["private"]
    if damage == "params":
        del old["params"]
    result = review.audit(raw, parallel=True)["parallel"]
    assert result["counts"]["confirmed_warnings"] == 0 and result["counts"]["warnings"] == 1
    assert result["rows"][0]["decision"] == expected


def test_combined_cli_includes_both_diagnostics_without_changing_default(monkeypatch, tmp_path, capsys):
    raw = _case()
    monkeypatch.setattr(review.trajectory_cost, "sources", lambda src: [tmp_path / "FL01-r1.json"])
    monkeypatch.setattr(review.holmes_io, "read_response", lambda path: raw)
    path = tmp_path / "check.json"
    assert review.main(["--parallel", "--check-filters", "--out", str(path)]) == 0
    data = json.loads(path.read_bytes())
    assert json.loads(capsys.readouterr().out) == data["parallel"]
    assert "filter_checks" in data and data["counts"]["state_parallel"] == 1
    with pytest.raises(SystemExit):
        review.main(["--parallel", "--out", str(path)])
