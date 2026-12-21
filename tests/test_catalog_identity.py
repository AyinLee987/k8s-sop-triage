"""The same locally contradicted row must not support a claim or timing bound."""

import json

import pytest
from test_catalog_coach import live
from test_catalog_scope import GAP, POD, inspect, record
from test_product_route_review import PREMISE, make
from test_recommendation_review import FRONT, run, scene

from triage import catalog_coach


def _label(message, pod, labels):
    # Only the first row disagrees. The others would still make a plausible subset.
    start = pod + "/server: {"
    assert message["content"].count(start) > 1
    message["content"] = message["content"].replace(start, start + json.dumps(labels)[1:-1] + ",", 1)


@pytest.mark.parametrize("slot,pod,app", [(3, POD, "recommendationservice"), (5, FRONT, "frontend")])
@pytest.mark.parametrize("key", ["hostname", "pod", "pod_name", "app", "container", "namespace"])
@pytest.mark.parametrize("valid", [True, False])
def test_bound_and_live_check_agree_on_row_origin(slot, pod, app, key, valid):
    raw, current = scene(), live()
    correct = {"app": app, "container": "server", "namespace": "boutique"}.get(key, pod)
    labels = {key: correct if valid else "other"}
    _label(raw["messages"][slot], pod, labels)
    _label(current[slot], pod, labels)
    assert bool(run(raw)) is valid
    note = catalog_coach.context(current)
    assert bool(note) is (valid or slot == 5)
    assert bool(note and "route" in note) is valid


@pytest.mark.parametrize("key", ["hostname", "pod", "pod_name", "app", "container", "namespace"])
def test_archived_claim_rejects_an_internal_source_conflict(key):
    correct = {"app": "recommendationservice", "container": "server", "namespace": "boutique"}.get(key, POD)
    for value in (correct, None, "other"):
        raw = record()
        message = raw["messages"][3]
        first, rest = message["content"].split("\n", 1)
        first = json.dumps({**json.loads(first), key: value})
        message["content"] = raw["tool_calls"][1]["result"]["data"] = first + "\n" + rest
        assert bool(inspect(raw)) is (value == correct)


@pytest.mark.parametrize("tail", ["，上述说法有误。", "，实际由 frontend 调用。", "，撤回。", "器内调用"])
def test_archived_gap_must_not_be_a_retracted_or_partial_premise(tail):
    assert inspect(record(GAP))
    assert inspect(record(GAP.split("，无法")[0] + tail)) is None


def test_premise_bound_to_another_service_is_not_a_recommendation_claim():
    raw = record()
    value = json.loads(raw["result"])
    value["unexplained"] = []
    value["not_causes"].append({"object": "frontend", "why": GAP})
    raw["messages"][-1]["content"] = raw["result"] = json.dumps(value)
    assert inspect(raw) is None


@pytest.mark.parametrize("index", [3, 5])
@pytest.mark.parametrize("key", ["app", "hostname"])
def test_archived_route_needs_both_pages_to_have_consistent_sources(index, key):
    raw = make()
    assert inspect(raw)["kind"] == "product_route"
    msg = raw["messages"][index]
    first, rest = msg["content"].split("\n", 1)
    msg["content"] = json.dumps({**json.loads(first), key: "different"}) + "\n" + rest
    assert inspect(raw) is None


def test_archived_route_with_explicit_retraction_is_silent():
    assert inspect(make(PREMISE + "\n撤回上面的说法。")) is None
