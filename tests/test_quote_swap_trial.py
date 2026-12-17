"""Show the assumption violated by an intentionally mismatched synthetic provider."""

import json
from copy import deepcopy

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels

from scripts import quote_swap_trial as trial

logs = harness.logs


def test_identical_aliases_and_tool_receipts_cannot_establish_origin(logs):
    groups = panels()
    before = deepcopy(groups)
    report = trial.measure(harness.boundary()[0], logs, groups)
    assert before == groups
    assert report["dispatches"] == {"frontend": 90, "probes": 90}
    assert (
        report["formats"]["plain"]
        == report["formats"]["grouped"]
        == {
            "swaps": 36,
            "checks": 180,
            "identical_replies": 6,
            "unchanged_decisions": 6,
            "wrong_edit": 50,
            "wrong_confirmation": 50,
            "other_witness": 20,
            "same_verdict_and_edit": 60,
        }
    )
    for private in ("example-", "tap", "Unimplemented", "request error", "http.req.id"):
        assert private not in json.dumps(report)


@pytest.mark.parametrize("grouped", [True, False])
def test_exchange_only_last_request_changes_recovery_in_both_directions(logs, grouped):
    a, b = panels()[:2]
    api = harness.boundary()[0]

    def inspect(first, other):
        _, _, _, _, _, checks, _, _ = trial._run(api, logs, first, other, grouped)
        return checks[-1]

    assert inspect(a, a).state == inspect(b, a).state == "confirmed"
    assert inspect(b, b).state == inspect(a, b).state == "counterexample"
    assert "第 15、16 行" in inspect(a, b).replacement


def test_control_requires_intact_go_panels_before_switching_readers(logs):
    groups = panels()
    groups[1]["observations"].reverse()
    with pytest.raises(ValueError):
        trial.measure(harness.boundary()[0], logs, groups)
