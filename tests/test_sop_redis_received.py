"""Only observed, bound current API pages can contradict a new-only attribution."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_redis_clear_replay import CLEAR, WRONG, script
from sop_redis_event_replay import tools_for
from sop_redis_peer_replay import CONTROLS, NEW, NOW, OLD, SECOND, event, fixture
from sop_redis_received_replay import _ORDERS, _TIMINGS, exercise, request, sample

from triage.agents import CodeSopAgent, redis_peer, sop_steps
from triage.llm import FakeLLM


@pytest.mark.parametrize("case", _TIMINGS)
@pytest.mark.parametrize("witness", [OLD, SECOND])
@pytest.mark.parametrize("order", _ORDERS)
def test_compare_both_observed_replicas_independently_of_the_order(case, witness, order):
    counts = sample(case, witness, order)
    assert not counts["off"]["held"]
    for key in ("review", "read"):
        assert counts[key]["held"] == counts[key]["cited"] == 1
        assert counts[key]["duplicates"] == 0
    assert counts["review"] == counts["read"]


@pytest.mark.parametrize("case", CONTROLS)
@pytest.mark.parametrize("order", _ORDERS)
def test_ineligible_or_unrelated_old_errors_do_not_change_the_result(case, order):
    counts = sample(case, OLD, order)
    assert counts["off"] == counts["review"] == counts["read"]
    assert not counts["read"]["held"]


def _notes(tools):
    return [e for e in tools.trace.events if e.get("name") == "redis_peer_sample"]


@pytest.mark.parametrize("extra", [False, True])
@pytest.mark.parametrize("serial", [False, True])
@pytest.mark.parametrize("missing", [False, True])
def test_one_missing_page_does_not_erase_a_valid_second_page(extra, serial, missing):
    cluster = fixture("second", True)
    if missing:
        del cluster.logs[OLD]
    cluster.logs[SECOND] = [event(detail="private-test-observation")]
    batch = [request(OLD, 1), request(SECOND, 2, namespace=NS, previous=False, tail=60)]
    pages = [[x] for x in batch] if serial else [batch]
    result, model, tools = exercise(cluster, pages, extra=extra, duplicates=0)
    notes = _notes(tools)
    assert [(n["pod"], n["state"]) for n in notes] == [
        (OLD, "unavailable" if missing else "no_pair"),
        (SECOND, "conflict"),
    ]
    assert all(n["cached"] and n["source"] == "received" for n in notes)
    assert result.stop_reason == "submitted" and not model.script
    assert result.notes == ["free_investigation", "redis_peer_review"]
    assert result.diagnosis.status == "undetermined" and not result.diagnosis.object
    assert "private-test-observation" in str(model.seen[-1])
    assert "private-test-observation" not in repr((result, tools.trace.events))
    assert tools.budget.tool_calls == 10 and not tools.budget.duplicate_calls
    assert tools.budget.model_calls == 3 + int(serial)


@pytest.mark.parametrize("extra", [False, True])
def test_the_free_loop_still_pays_for_its_own_duplicate(extra):
    batch = [request(SECOND, i) for i in range(2)]
    result, _, tools = exercise(fixture("second", True), [batch], duplicates=1, extra=extra)
    assert result.diagnosis.status == "undetermined" and tools.budget.duplicate_calls == 1
    assert len(_notes(tools)) == 1
    stopped, _, limited = exercise(fixture("second", True), [batch], duplicates=0, extra=extra)
    assert stopped.stop_reason == "no_progress_repeated_calls" and not _notes(limited)


def _collector():
    tools = tools_for(fixture("second", True))
    overview = tools.overview()
    branch = sop_steps.find_abnormal(overview)[0]
    evidence = sop_steps.collect_branch_evidence(tools, branch)
    return redis_peer.collect_peers(evidence, overview, NS)


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "elsewhere"},
        {"previous": True},
        {"previous": 0},
        {"tail": "60"},
        {"tail": 59},
        {"tail": True},
        {"pod": NEW},
        {"pod": []},
        {"pod": "worker-other"},
        {"other": 1},
    ],
)
def test_scope_is_bound_to_the_argument_and_to_the_output(change):
    peers = _collector()
    peers.observe({"pod": SECOND, **change}, {"pod": SECOND, "lines": [event()], "previous": False})
    assert peers.received == {}


@pytest.mark.parametrize(
    "change",
    [
        {"pod": OLD},
        {"namespace": "elsewhere"},
        {"error": "denied"},
        {"truncated": True},
        {"previous": 0},
        {"previous": True},
        {"lines": [1]},
        {"lines": [event()] * 61},
        {"omitted_earlier_lines": 60},
        {"lines": []},
        {"lines": None},
    ],
)
def test_bad_receipts_and_disagreeing_repeats_are_not_evidence(change):
    peers = _collector()
    args = {"pod": SECOND}
    page = {"pod": SECOND, "lines": [event()], "previous": False}
    peers.observe(args, page)
    assert list(peers.received[SECOND].values()) == [NOW]
    peers.observe(args, {**page, **change})
    peers.observe(args, page)
    assert peers.received[SECOND] is None


def test_dispatched_evidence_is_not_raw_text_or_a_mutable_cache_reference():
    peers = _collector()
    page = {"pod": SECOND, "lines": [event(detail="private-observation")], "previous": False}
    saved = deepcopy(page)
    args = {"pod": SECOND}
    peers.observe(args, page)
    assert page == saved and "private-observation" not in str(vars(peers))
    page["lines"] = []
    assert list(peers.received[SECOND].values()) == [NOW]
    peers.observe(args, {"pod": SECOND, "lines": [event("2026-11-20T10:05:14Z")], "previous": False})
    assert peers.received[SECOND] is None


@pytest.mark.parametrize(
    "answer",
    [CLEAR, {**WRONG, "cause_category": "other"}, {**WRONG, "object": {"kind": "Secret", "name": "other"}}],
)
def test_other_diagnoses_do_not_consume_these_pages(answer):
    result, _, tools = exercise(fixture("second", True), [[request(SECOND, 1)]], answer=answer)
    assert not _notes(tools) and "redis_peer_review" not in result.notes


def test_batched_submission_and_a_trace_of_an_unexecuted_tool_are_not_a_receipt():
    tools = tools_for(fixture("second", True))
    tools.trace.add(
        type="tool", name="get_logs", args={"pod": SECOND, "namespace": NS, "previous": False, "tail": 60}
    )
    seq = script("together", WRONG)
    seq[-1].tool_calls[0] = request(SECOND, 0)
    result = CodeSopAgent(FakeLLM(seq), review_redis_auth=True).diagnose("check", NS, tools)
    assert result.diagnosis.status == "root_cause_found" and not _notes(tools)
    assert not any(SECOND in cmd and "logs" in cmd for cmd in tools.runner.calls)
