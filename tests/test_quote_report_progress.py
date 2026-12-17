"""A draft with multiple evidence items must be coherent at its final receipt."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels
from test_quote_progress import _open

from scripts import quote_capture as live
from scripts.quote_report_trial import _report
from triage import quote_statement

logs = harness.logs


def _block(*claims):
    block = _report(8, claims[0])
    items = block["root_causes"][0]["evidence"]
    for claim in claims[1:]:
        items.extend(["其他证据保留。", _report(8, claim)["root_causes"][0]["evidence"][1]])
    block["root_causes"].insert(
        0, {**deepcopy(block["root_causes"][0]), "object": "catalog", "evidence": ["保留。"]}
    )
    block["not_causes"] = [{"object": "catalog", "why": "尚无证据。"}]
    return block


def _run(panel, block, *, batch=2, calls=8, requests=8, refs=None):
    return panel.verify_report(
        block,
        panel.receipts if refs is None else refs,
        batch_size=batch,
        max_calls=calls,
        max_requests=requests,
    )


def _draft(panel, block, result):
    assert result.checks == panel.inspect_report(block, result.receipts)
    assert result.receipts == panel.receipts
    draft = panel.preview_report(block, result.receipts)
    decision = result.stop == "decided"
    expected = deepcopy(block)
    for j, check in enumerate(result.checks):
        assert (check.cause, check.evidence) == (1, 2 * j + 1)
        item = _report(8, check.claim)
        independent = panel.inspect(item, result.receipts)
        assert replace(independent, cause=1, evidence=2 * j + 1) == check
        if check.replacement:
            expected["root_causes"][1]["evidence"][2 * j + 1] = check.replacement
    if decision and expected != block:
        assert draft == expected
        draft["root_causes"][0]["evidence"].clear()
        assert panel.preview_report(block, result.receipts) == expected
    else:
        assert draft is None


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize("order", [("registered", "recovery"), ("recovery", "registered")])
@pytest.mark.parametrize("pause", [0, 1, 2, 3, 4])
def test_later_read_moves_a_previous_citation_to_an_earlier_frontend_pair(logs, grouped, order, pause):
    panel, runner = _open(logs, grouped=grouped)
    block = _block(*order)
    before = deepcopy(block)
    panel.probe(panel.requests[4:6])
    early = panel.receipts
    key = order.index("registered")
    check = panel.inspect_report(block, early)[key]
    assert check.refuted == 1 and "第 11、12 行对应补查 #2" in check.replacement
    partial = _run(panel, block, calls=pause)
    assert partial.calls == len(runner.reads) == max(1, pause)
    assert partial.stop == ("decided" if pause == 4 else "budget")
    _draft(panel, block, partial)
    assert _run(panel, block, calls=pause) == partial
    final = _run(panel, block)
    assert (final.calls, final.checked, final.stop) == (4, 8, "decided")
    assert final.checks[key].refuted == 2
    assert "第 3、4 行对应补查 #3" in final.checks[key].replacement
    assert panel.inspect_report(block, early) is panel.preview_report(block, early) is None
    assert _run(panel, block, refs=early) is None
    _draft(panel, block, final)
    assert block == before and len(runner.reads) == 4 and not runner.repeats
    assert "example-" not in repr(final)


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("batch", [1, 2, 3, 7, 64])
def test_first_decisive_batch_for_the_whole_set(logs, grouped, index, batch):
    panel, runner = _open(logs, index, grouped)
    block = _block(*quote_statement.CLAIMS)
    assert panel.verify(block, panel.receipts, batch_size=batch, max_calls=8, max_requests=8) is None
    assert not runner.reads
    result = _run(panel, block, batch=batch)
    target = 7 if index == 2 else 8
    calls = (target + batch - 1) // batch
    assert result.stop == "decided" and result.calls == len(runner.reads) == calls
    assert result.checked == min(8, calls * batch)
    assert sum(c.state == "counterexample" for c in result.checks) == [0, 2, 5][index]
    _draft(panel, block, result)
    assert _run(panel, block, batch=batch, calls=0, requests=0) == result
    assert panel.inspect(block, result.receipts) is panel.preview(block, result.receipts) is None


@pytest.mark.parametrize(
    "mode",
    [
        "duplicate",
        "other",
        "split",
        "wrong_size",
        "wrong_query",
        "unknown_suffix",
        "missing",
        "surrogate",
        "stale",
        "cloned",
        "foreign",
        "bad_limit",
    ],
)
def test_whole_report_preflight_before_any_new_probe(logs, mode):
    panel, runner = _open(logs)
    block = _block("registered", "recovery")
    other, cause = block["root_causes"]
    items = cause["evidence"]
    refs = panel.receipts
    if mode == "duplicate":
        items[-1] = items[1]
    if mode in ("other", "split"):
        if mode == "split":
            other["object"] = "frontend"
        other["evidence"].append(items.pop())
    if mode == "wrong_size":
        items[-1] = items[-1].replace("8 笔", "9 笔")
    if mode == "wrong_query":
        items[-1] = items[-1].replace("#1", "#2")
    if mode == "unknown_suffix":
        items[-1] += "待确认。"
    if mode == "missing":
        del cause["confidence"]
    if mode == "surrogate":
        items[-1] = "\ud800"
    if mode == "stale":
        panel.probe(panel.requests[0:1])
    if mode == "cloned":
        refs = (replace(refs[0]),)
    if mode == "foreign":
        refs = _open(logs)[0].receipts
    start = len(runner.reads)
    assert _run(panel, block, refs=refs, batch=True if mode == "bad_limit" else 2) is None
    assert len(runner.reads) == start


def test_no_partial_draft_when_an_unobserved_step_remains_after_all_probes(logs):
    group = panels()[2]
    group["observations"] = [deepcopy(group["observations"][1]) for _ in range(8)]
    api, runner = harness.boundary()
    panel = live._Panel(api, logs, group, grouped=True)
    block = _block("registered", "recovery")
    partial = _run(panel, block, requests=3)
    assert partial.stop == "budget" and partial.checked == 3
    _draft(panel, block, partial)
    result = _run(panel, block)
    assert result.stop == "exhausted" and result.checked == 8
    assert [c.state for c in result.checks] == ["counterexample", "unknown"]
    _draft(panel, block, result)
    assert len(runner.reads) == 5


def test_reusing_an_evidence_list_in_another_field_cannot_spread_edits(logs):
    panel, _ = _open(logs)
    block = _block("registered", "recovery")
    block["unexplained"] = block["root_causes"][1]["evidence"]
    result = _run(panel, block)
    draft = panel.preview_report(block, result.receipts)
    assert draft["unexplained"] == block["unexplained"] != draft["root_causes"][1]["evidence"]


def test_concurrent_attempts_share_one_budget_and_failure_seals_all_claims(logs):
    panel, runner = _open(logs)
    block = _block("registered", "recovery")
    first = panel.receipts
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _run(panel, block, calls=1, refs=first), range(2)))
    assert sum(r is None for r in results) == len(runner.reads) == 1
    refs = panel.receipts
    runner.damage = "body"
    with pytest.raises(ValueError):
        _run(panel, block)
    assert _run(panel, block, refs=refs) is panel.preview_report(block, refs) is None
    assert len(runner.reads) == 2
