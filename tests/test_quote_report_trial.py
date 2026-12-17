"""Independent report-level expectations. All evidence is synthetic."""

import json
from copy import deepcopy

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels

from scripts import quote_report_trial as trial

logs = harness.logs


def test_paired_report_controls_and_all_five_budgets(logs):
    api, runner = harness.boundary()
    groups = panels()
    original = deepcopy(groups)
    report = trial.measure(api, logs, groups)
    assert groups == original
    assert report["dispatches"] == {"frontend": 45, "probes": 36}
    assert len(runner.reads) == 36
    table = report["strategies"]
    for arm, counts in {
        "none": (0, 0, 0),
        "first": (9, 0, 0),
        "first8": (72, 19, 16),
        "spread8": (72, 20, 16),
        "all": (162, 21, 24),
    }.items():
        row = table[arm]
        assert (row["requests_checked"], row["corrected"], row["confirmed"]) == counts
        assert row["reports"] == 45 and row["false_claims"] == 21
        assert row["confirmed"] + row["unresolved_true"] == 24
        assert row["corrected"] + row["unresolved_false"] == 21
        assert row["false_edits"] == row["wrong_confirmations"] == 0
    for token in ("example-", "http.req", "shippingservice", "Unimplemented", "recover_both"):
        assert token not in json.dumps(report)


def _run(logs, group, arm):
    session = trial.quote_probe_dispatch.BatchSession(harness.boundary()[0], logs, group["lines"])
    _, _, checks, _ = trial._freeze(session, trial.quote_batch_trial._reader(group), arm)
    return {c.claim: c for c in checks}


def test_tail_only_recovery_does_not_refute_entry_or_method_failure(logs):
    group = panels()[-2]
    head = _run(logs, group, "first8")
    assert {c.state for c in head.values()} == {"unknown"}
    spread = _run(logs, group, "spread8")
    for claim in ("entered", "registered", "returned"):
        assert spread[claim].state == "unknown"
    complete = _run(logs, group, "all")
    for claim in ("entered", "registered", "returned"):
        assert complete[claim].state == "confirmed"
    for claim in ("recovery", "continuous"):
        assert spread[claim].state == complete[claim].state == "counterexample"
        text = spread[claim].replacement
        assert "第 75、76 行对应补查 #2 第 1 条" in text
        assert "服务端拦截器返回 OK" in text and "报价方法返回 Unimplemented" in text
        assert "example-" not in text


def test_even_spacing_can_miss_all_recoveries_under_a_repeating_fault(logs):
    group = panels()[-1]
    head = _run(logs, group, "first8")
    spread = _run(logs, group, "spread8")
    assert head["recovery"].state == "counterexample"
    assert spread["recovery"].state == "unknown"
    assert _run(logs, group, "all")["recovery"].refuted == 5


@pytest.mark.parametrize("arm", ["first", "first8", "spread8", "all"])
def test_problematic_receipts_cannot_be_used_for_a_draft(logs, arm):
    group = panels()[-2]
    session = trial.quote_probe_dispatch.BatchSession(harness.boundary()[0], logs, group["lines"])
    reader = trial.quote_batch_trial._reader(group)

    def altered(ids):
        result = reader(ids)
        result["rows"][-1]["tap"] = 0
        return result

    with pytest.raises(ValueError):
        trial._freeze(session, altered, arm)
