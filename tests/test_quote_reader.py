"""Two frozen synthetic submissions, no reader or backend invoked here."""

import json
from pathlib import Path

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels

from scripts import quote_reader_score as score

logs = harness.logs


def answers():
    return json.loads((Path(__file__).with_name("fixtures") / "quote_reader_answers.json").read_bytes())


def test_replay_crossed_readers_without_cases_or_backends(logs):
    groups = panels()
    sheets = score.task.collect(harness.boundary()[0], logs, groups)
    for sheet in sheets.values():
        assert '"case"' not in score.task.render(sheet)
    for a, b in zip(sheets["A"].values(), sheets["B"].values(), strict=True):
        assert a["frontend"] == b["frontend"]
        assert ("requests" in a["rows"][0]) != ("requests" in b["rows"][0])
    result = score.measure(harness.boundary()[0], logs, groups, answers())
    for report in (*result["formats"].values(), *result["readers"].values()):
        assert report["pages"] == 8 and report["claims"] == 40
        assert report["correct_verdict"] == report["strict"] == 40
        assert report["exact_witness"] == report["counterexamples"] == 18
        assert (report["supported"], report["unknown"], report["unsupported_yes"]) == (16, 6, 0)


def test_correct_verdict_distinct_from_citation_or_overclaim():
    replies = answers()["A"]["Q4"]
    altered = [["example-2", 2, 1], ["example-9", 2, 5], "T", "?", replies[-1]]
    counts = score._grade(replies, altered)
    assert counts["correct_verdict"] == 3
    assert counts["strict"] == counts["exact_witness"] == counts["unsupported_yes"] == 1


@pytest.mark.parametrize(
    "reply", [None, False, 1, "F", ["example-2", True, 1], ["id", 2, 0], [], ["id", 1, 1.0]]
)
def test_invalid_witness_never_counted(reply):
    with pytest.raises(ValueError):
        score._grade(["?"] * 5, ["?"] * 4 + [reply])


@pytest.mark.parametrize("fault", ["reader", "page", "reply", "rules", "format"])
def test_refuse_if_scope_or_either_input_changes(logs, monkeypatch, fault):
    response = answers()
    if fault == "reader":
        response.pop("B")
    if fault == "page":
        response["A"]["Q9"] = []
    if fault == "reply":
        response["B"]["Q2"].pop()
    if fault == "rules":
        monkeypatch.setattr(score.task, "_RULES", "changed")
    if fault == "format":
        monkeypatch.setattr(score.task, "_GROUPED_A", {1, 3})
    with pytest.raises(ValueError):
        score.measure(harness.boundary()[0], logs, panels(), response)
