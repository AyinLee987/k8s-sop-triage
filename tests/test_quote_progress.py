"""A later batch is authorized only while one in-scope statement remains unresolved."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from math import ceil

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels

from scripts import quote_capture as live
from scripts.quote_report_trial import _report

logs = harness.logs


def _open(logs, index=2, grouped=True):
    api, runner = harness.boundary()
    return live._Panel(api, logs, panels()[index], grouped=grouped), runner


def _run(panel, block, *, batch=2, calls=8, requests=8, receipts=None):
    return panel.verify(
        block,
        panel.receipts if receipts is None else receipts,
        batch_size=batch,
        max_calls=calls,
        max_requests=requests,
    )


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize("batch", [1, 2, 3, 7, 8, 64])
@pytest.mark.parametrize(
    "index,claim,minimum",
    [(0, "entered", None), (1, "recovery", 8), (2, "continuous", 2), (2, "registered", 2), (2, "recovery", 7)],
)
def test_decision_requires_a_real_counterexample_or_complete_confirmation(
    logs, grouped, batch, index, claim, minimum
):
    panel, runner = _open(logs, index, grouped)
    report = _report(8, claim)
    before = deepcopy(report)
    result = _run(panel, report, batch=batch)
    assert report == before and result.stop == "decided"
    assert result.calls == len(runner.reads) == ceil((minimum or 8) / batch)
    assert result.checked == min(result.calls * batch, 8)
    assert result.receipts == panel.receipts
    assert result.check == panel.inspect(report, result.receipts)
    assert "example-" not in repr(result)
    if minimum:
        assert result.check.state == "counterexample"
        assert f"第 {minimum * 2 - 1}、{minimum * 2} 行" in result.check.replacement
        assert panel.preview(report, result.receipts)
    else:
        assert result.checked == result.check.confirmed == 8 and result.check.state == "confirmed"
        assert panel.preview(report, result.receipts) is None
    assert _run(panel, report, batch=1) == result
    assert len(runner.reads) == result.calls


@pytest.mark.parametrize(
    "calls,requests,checked", [(0, 8, 0), (8, 0, 0), (1, 8, 3), (2, 4, 4), (5, 5, 5), (2, 6, 6)]
)
def test_total_limits_include_previous_verification_and_retry_does_not_replenish(
    logs, calls, requests, checked
):
    panel, runner = _open(logs)
    report = _report(8, "recovery")
    first = _run(panel, report, batch=3, calls=calls, requests=requests)
    assert first.stop == "budget" and first.check.state == "unknown"
    assert first.checked == checked and first.calls == len(runner.reads) == ceil(checked / 3)
    assert _run(panel, report, batch=4, calls=calls, requests=requests) == first
    resumed = _run(panel, report, batch=1)
    assert resumed.checked == 7 and resumed.stop == "decided"
    assert resumed.calls == first.calls + 7 - checked
    assert resumed.check.refuted == 1 and resumed.receipts[: len(first.receipts)] == first.receipts
    assert panel.inspect(report, first.receipts) is None


@pytest.mark.parametrize("index", [0, 2])
def test_manual_reads_are_counted_and_cannot_be_repeated(logs, index):
    panel, runner = _open(logs, index)
    report = _report(8, "registered")
    panel.probe(panel.requests[1:3])
    result = _run(panel, report, calls=1)
    assert result.stop == ("budget" if index == 0 else "decided")
    assert result.checked == 2 and result.calls == len(runner.reads) == 1
    last = _run(panel, report, batch=8)
    assert last.check.state == ("confirmed" if index == 0 else "counterexample")
    assert last.calls == len(runner.reads) == (2 if index == 0 else 1)
    assert not runner.repeats


@pytest.mark.parametrize("key", ["batch", "requests", "calls"])
@pytest.mark.parametrize("value", [None, True, 1.0, -1, "1", []])
def test_invalid_limit_never_spends_a_call(logs, key, value):
    panel, runner = _open(logs)
    assert _run(panel, _report(8, "registered"), **{key: value}) is None
    assert not runner.reads and len(panel.receipts) == 1


@pytest.mark.parametrize(
    "mode", ["stale", "foreign", "cloned", "other", "multiple", "size", "zero", "many", "surrogate", "cyclic"]
)
def test_invalid_input_cannot_trigger_followups(logs, mode):
    panel, runner = _open(logs)
    block = _report(8, "registered")
    refs = panel.receipts
    if mode == "stale":
        panel.probe(panel.requests[:1])
    if mode == "foreign":
        refs = _open(logs)[0].receipts
    if mode == "cloned":
        refs = (replace(refs[0]),)
    if mode == "other":
        block["root_causes"][0]["object"] = "private"
    if mode == "multiple":
        block["root_causes"] *= 2
    if mode == "size":
        block = _report(7, "registered")
    if mode == "surrogate":
        block["explanation"] = "\ud800"
    if mode == "cyclic":
        block["cyclic"] = block
    before = len(runner.reads)
    assert _run(panel, block, batch={"zero": 0, "many": 65}.get(mode, 1), receipts=refs) is None
    assert len(runner.reads) == before


def test_explicitly_unknown_observations_stay_unknown_after_every_read(logs):
    # Neither unregistered process has a method return. This cannot prove
    # that no pair of consecutive returns exhibited recovery.
    group = panels()[2]
    group["observations"] = [deepcopy(group["observations"][1]) for _ in range(8)]
    api, runner = harness.boundary()
    panel = live._Panel(api, logs, group, grouped=True)
    result = _run(panel, _report(8, "recovery"))
    assert result.stop == "exhausted" and result.check.state == "unknown"
    assert result.checked == result.check.unknown == 8 and result.calls == len(runner.reads) == 4


def test_error_quarantines_the_stream_without_an_automatic_retry(logs):
    panel, runner = _open(logs)
    block = _report(8, "recovery")
    refs = panel.receipts
    runner.damage = "body"
    with pytest.raises(ValueError):
        _run(panel, block)
    assert len(runner.reads) == 1 and panel.inspect(block, refs) is None
    runner.damage = ""
    assert _run(panel, block, receipts=refs) is None
    assert len(runner.reads) == 1


def test_two_reviews_of_the_same_receipt_cannot_spend_twice(logs):
    panel, runner = _open(logs)
    start = panel.receipts
    block = _report(8, "registered")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _run(panel, block, receipts=start), range(2)))
    assert sum(r is None for r in results) == 1 and len(runner.reads) == 1
