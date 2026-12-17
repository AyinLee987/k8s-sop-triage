"""A newly recognized compact argument must not count as a historical delivery."""

from copy import deepcopy

import pytest
from test_coach_adapter import ToolCallResult, _dispatch, _pair
from test_coach_feedback_repro import Result
from test_coach_query_serialization import _unquoted
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_query_arguments_history import _history
from test_selector_dispatch_audit import _OMIT, _call, _raw
from test_table_columns import _service

from scripts import (
    coach_coverage,
    coach_feedback_repro,
    review_queue,
    tool_coach_replay,
)
from triage import (
    coach_feedback,
    endpoint_repair,
    query_arguments,
    query_outcome,
    tool_followup,
    tool_outcome,
    trajectory,
)


def _example(omit, *, parallel=False):
    calls = [_call(IP, omit, BAD_IP)]
    if parallel:
        calls.insert(0, _service())
    last = query(ADDRESS, OK)
    for key in omit:
        del last["result"]["params"][key]
    raw = _raw(calls, [last])
    raw["tool_calls"].reverse()
    return raw


@pytest.mark.parametrize("omit", _OMIT)
@pytest.mark.parametrize("parallel", [False, True])
@pytest.mark.parametrize("mode", coach_feedback.MODES)
def test_experiment_counts_only_the_prompts_that_its_serializer_could_deliver(
    omit, parallel, mode
):
    raw = _example(omit, parallel=parallel)
    before = deepcopy(raw)
    original = tool_coach_replay.review(raw, query_arguments=True)
    legacy = tool_coach_replay.review(raw, query_arguments=True, feedback_only=True)
    assert not legacy["reference_only"] and not original["reference_only"]
    assert len(original["rows"]) == 1 + int(parallel)
    assert bool(original["rows"][-1].get("local_only")) == bool(omit)
    expected = int(parallel) + int(not omit)
    assert len(legacy["rows"]) == expected
    report = coach_feedback_repro.audit(raw, Result, mode=mode)
    assert len(report["rows"]) == expected
    assert {r["call"] for r in report["rows"]} == {r["call"] for r in legacy["rows"]}
    coverage = coach_coverage.screen(raw, matched_budgets=True)
    assert coverage["ready"] and coverage["hints"] == coverage["v1_hints"] == expected
    assert raw == before


@pytest.mark.parametrize("omit", _OMIT)
def test_local_outcome_keeps_verified_address_evidence_and_actual_archive_positions(
    omit,
):
    raw = _example(omit)
    (hint,) = review_queue.local_entry(raw)["hints"]
    assert hint["issued"] == 1 and hint["call"] == 2
    assert hint["after"]["evidence_state"] == "checked"
    (link,) = hint["after"]["links"]
    assert link["call"] == 1 and link["issued"] == 2 and link["same_preview"]
    assert link["reply"] == "nonempty" and link["evidence"] == "endpoint_fields"
    assert link["fields"] == ["addresses"] and not link["missing"]
    assert tool_followup.audit(raw)["rows"][0]["status"] == "exact"


@pytest.mark.parametrize("first", _OMIT)
@pytest.mark.parametrize("second", _OMIT)
def test_same_scope_is_weaker_than_identical_original_wire_keys(first, second):
    raw = _raw([_call(IP, first, BAD_IP)], [_call(IP, second, BAD_IP)])
    earlier, later = tool_outcome.review(raw)["rows"]
    assert earlier["call"] == 1 and later["call"] == 2
    item = later["recurrence"]
    assert item["target"] == "same" and item["source"] == 1
    assert item["exact"] == (first == second)


@pytest.mark.parametrize("omit", [_OMIT[0], _OMIT[-1]])
@pytest.mark.parametrize("where", ["client", "result", "request", "function"])
@pytest.mark.parametrize("value", ["other", False, {}])
def test_one_text_body_per_claim(where, value, omit):
    raw = _example(omit)
    source = raw["tool_calls"][1]
    req = raw["messages"][2]["tool_calls"][0]
    bodies = {
        "client": source,
        "result": source["result"],
        "request": req,
        "function": req["function"],
    }
    bodies[where]["content"] = value
    with pytest.raises(ValueError):
        query_outcome.assess(
            req, raw["messages"][3], source, issued=1, turn=1, reason="address_index"
        )
    entry = review_queue.local_entry(raw)
    assert entry["group"] == "unverified"
    replay = tool_coach_replay.review(raw)
    if where in ("request", "function"):
        # The conflict was visible before consulting the archive.
        assert entry["hints"] == replay["rows"] == []
    else:
        assert not entry["hints"][0]["confirmed"] and not entry["hints"][0]["advice"]
        assert replay["rows"][0]["also_localized"] is False
    assert not any(
        p.summary["call"] == 2
        for p in endpoint_repair.proposals(raw, trajectory.review(raw))
    )
    assert not tool_outcome.review(raw)["rows"]


@pytest.mark.parametrize("mode", coach_feedback.MODES)
@pytest.mark.parametrize("kind", ["query", "log", "table"])
@pytest.mark.parametrize("where", ["client", "result", "request", "function"])
def test_no_serialized_hint_when_a_second_body_is_present(
    monkeypatch, mode, kind, where
):
    worker, call = _pair(kind)
    before = ToolCallResult.to_client_dict

    def conflicting(self):
        client = deepcopy(before(self))
        if where in ("client", "result"):
            (client if where == "client" else client["result"])["content"] = "other"
        return client

    monkeypatch.setattr(ToolCallResult, "to_client_dict", conflicting)
    if where in ("request", "function"):
        (worker if where == "request" else worker.function).content = "other"
    dispatch = coach_feedback.adapt(_dispatch, ToolCallResult, mode=mode)
    assert dispatch(call, worker) is call


@pytest.mark.parametrize("kind", ["jq", "table"])
@pytest.mark.parametrize("where", ["client", "result", "request", "function"])
def test_no_missing_quote_repair_from_duplicate_bodies(kind, where):
    req, fake = _unquoted(kind)
    bodies = {
        "client": fake.client,
        "result": fake.client["result"],
        "request": req,
        "function": req["function"],
    }
    bodies[where]["content"] = "extra"
    assert not query_arguments.confirmed(req, fake.reply, fake.client)
    assert coach_feedback.trial(req, fake, mode=coach_feedback.ARGUMENT_MODE) is None
    raw = _history([kind])
    raw["messages"][2]["tool_calls"][0] = req
    raw["tool_calls"][0] = fake.client
    assert not query_arguments.inspect(raw)["rows"]
    assert review_queue.freeze(raw)["group"] == "unverified"
    assert not tool_outcome.review(raw)["rows"]
