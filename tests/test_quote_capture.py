"""No foreign or stale quote transcript may authorize a report change."""

from copy import deepcopy
from dataclasses import replace

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels

from scripts import quote_capture as live
from scripts import quote_capture_trial as trial

logs = harness.logs


def report():
    return trial.quote_report_trial._report(8, "registered")


def test_all_swaps_blocked_with_same_valid_decisions(logs):
    result = trial.measure(harness.boundary()[0], logs, panels())
    assert result["dispatches"] == {"frontend": 18, "probes": 18}
    assert (
        result["formats"]["plain"]
        == result["formats"]["grouped"]
        == {
            "corrected": 21,
            "confirmed": 24,
            "identical": 6,
            "swaps": 36,
            "rejected": 180,
        }
    )


@pytest.mark.parametrize("grouped", [True, False])
def test_detached_mutation_cannot_rewrite_capture_or_latest_citation(logs, monkeypatch, grouped):
    groups = panels()
    monkeypatch.setattr(live.quote_batch, "capture", lambda _: groups)
    current = live.capture(harness.boundary()[0], logs, None, grouped=grouped)[2]
    groups[2]["observations"][1].update(groups[0]["observations"][1])
    first = current.receipts
    assert current.inspect(report(), first).state == "unknown"
    returned = current.probe(current.requests[4:])
    returned["rows"].clear()
    middle = current.receipts
    check = current.inspect(report(), middle)
    assert "第 11、12 行对应补查 #2" in check.replacement
    current.probe(current.requests[:4])
    assert current.preview(report(), middle) is None
    assert current.inspect(report(), first) is None
    assert "第 3、4 行对应补查 #3" in current.inspect(report(), current.receipts).replacement
    assert "example-" not in repr(current.receipts)


def test_requires_actual_refs_in_order_even_for_identical_receipts(logs):
    api, _ = harness.boundary()
    current = live._Panel(api, logs, panels()[2], grouped=True)
    another = live._Panel(api, logs, panels()[2], grouped=True)
    for panel in (current, another):
        panel.probe(panel.requests[:3])
        panel.probe(panel.requests[3:])
    a, b, c = current.receipts
    d, e, f = another.receipts
    for wrong in (
        (a, b, f),
        (d, b, c),
        (a, e, c),
        (d, e, f),
        (a, c, b),
        (a, c),
        (a, b, b),
        (a, b, replace(c)),
        deepcopy((a, b, c)),
        [a, b, c],
        (a, b, c, c),
        None,
    ):
        assert current.inspect(report(), wrong) is None
        assert current.preview(report(), wrong) is None
    assert current.preview(report(), (a, b, c))


@pytest.mark.parametrize(
    "damage", ["param", "context", "history", "body", "dual", "params", "twice", "id", "response"]
)
def test_interrupted_probe_invalidates_preceding_witness(logs, damage):
    api, runner = harness.boundary()
    current = live._Panel(api, logs, panels()[2], grouped=True)
    current.probe(current.requests[:3])
    refs = current.receipts
    assert current.preview(report(), refs)
    runner.damage = damage
    with pytest.raises(ValueError):
        current.probe(current.requests[3:5])
    assert current.preview(report(), refs) is None
    assert current.inspect(report(), refs) is None
    runner.damage = ""
    with pytest.raises(ValueError):
        current.probe(current.requests[5:])


def test_reject_ineligible_requests_before_dispatch_and_detect_changed_transcript(logs):
    api, runner = harness.boundary()
    current = live._Panel(api, logs, panels()[2], grouped=True)
    ids = current.requests
    current.probe(ids[:2])
    refs = current.receipts
    for invalid in ([], (), ids[:1], ids[:4], (ids[4], ids[4]), ("unlisted",), (False,), list(ids[2:])):
        with pytest.raises(ValueError):
            current.probe(invalid)
    assert len(runner.reads) == 1
    assert current.preview(report(), refs)
    current._session.messages[-1]["content"] += " "
    assert current.preview(report(), refs) is None
    with pytest.raises(ValueError):
        current.probe(ids[2:])
