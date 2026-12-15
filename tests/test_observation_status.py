"""A failed run cannot contribute timing samples while the report consumer refuses it."""

import json

import pytest
from test_checkout_intervals import order, trace

from triage.checkout_intervals import analyze
from triage.holmes_io import diagnosis_block
from triage.log_window import audit
from triage.trajectory import review


def final(record, text):
    record["result"] = record["messages"][-1]["content"] = text


@pytest.mark.parametrize("where", ["outer", "last", "report", "postscript"])
@pytest.mark.parametrize(
    "problem",
    [
        {"exit": 1},
        {"exit": False},
        {"holmes_exit": None},
        {"exit": "0"},
        {"finish_reason": "length"},
        {"error": 0},
        {"error": {}},
        {"error": []},
    ],
)
def test_explicit_run_failure_blocks_all_consumers_without_publishing_counts(where, problem):
    record = trace(order())
    if where == "outer":
        record.update(problem)
    elif where == "last":
        record["messages"][-1].update(problem)
    else:
        block = json.dumps({"root_causes": [], **problem})
        text = block if where == "report" else chr(96) * 3 + "json\n" + block + "\n" + chr(96) * 3 + "\nA note"
        final(record, text)
        assert diagnosis_block(text)[1] in ("reported_error", "incomplete_answer")
    assert audit(record) == {"state": "abstain", "counts": {}, "findings": []}
    assert analyze(record) == {
        "version": 1,
        "state": "abstain",
        "samples": [],
        "controls": [],
        "rpc_linked": False,
    }
    verdict = review(record)
    assert verdict["state"] == "abstain"
    assert "run_error" in {f["code"] for f in verdict["findings"]}


@pytest.mark.parametrize("text", ["prose", '{"root_causes":[', '{"root_causes":[]}'])
def test_observation_consumer_needs_finished_tool_evidence_independent_of_report_format(text):
    record = trace(order())
    record.update(exit=0, holmes_exit=0, finish_reason="stop")
    final(record, text)
    assert audit(record)["state"] == "ok"
    assert len(analyze(record)["samples"]) == 1
