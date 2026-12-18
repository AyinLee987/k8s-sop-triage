"""A known discovery/v1 backend is an opt-in fixture assumption, never an observed failure."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import CORRECT, FIRST, MEMBERS, SECOND, _prefix
from test_endpoint_query import IP, query
from test_endpoint_retry import BOTH
from test_tool_preflight import _executor, _model

from scripts import tool_preflight as preflight
from triage import (
    dispatch_draft,
    dispatch_response,
    dispatch_review,
    first_address_draft,
)

_API = "discovery.k8s.io/v1"


def _plan(*turns):
    return _prefix(*turns)[0]


def _proposal(prefix, api=_API):
    before = deepcopy(prefix)
    draft = first_address_draft.prepare(prefix, api_version=api)
    response = dispatch_response.prepare_known_slice(prefix[:-1], _model(prefix[-1]), api_version=api)
    assert draft.summary() == response.summary()
    if draft.message is None:
        assert response.message is None
    else:
        assert response.message.model_dump(**dispatch_response._WIRE) == draft.message
    assert prefix == before
    return draft


@pytest.mark.parametrize(
    "expr", [SECOND, MEMBERS, "[" + MEMBERS + "]", FIRST, preflight.trial.endpoint._REPEATED]
)
@pytest.mark.parametrize("omit", [False, True])
def test_first_probe_drops_only_the_extra_access_and_does_not_invent_prior_evidence(expr, omit):
    prefix = _plan([query(expr)])
    fn = prefix[-1]["tool_calls"][0]["function"]
    if omit:
        fn["arguments"] = json.dumps({k: v for k, v in json.loads(fn["arguments"]).items() if v is not None})
    (notice,) = dispatch_review.plan(prefix, static_checks=True).items
    assert notice.params is None and not notice.summary["prior"] and notice.summary["reason"] == "address_index"
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"
    draft = _proposal(prefix)
    assert draft.positions == (1,) and draft.state == "ready"
    revised = deepcopy(prefix[-1])
    revised["tool_calls"][0]["function"]["arguments"] = fn["arguments"].replace(".ip", "")
    assert draft.message == revised
    assert _proposal([*prefix[:-1], draft.message]).state == "unchanged"


@pytest.mark.parametrize("api", [None, "v1", "discovery.k8s.io/v1beta1", False, {}, 1, _API + " "])
def test_no_inferred_api_binding(api):
    assert _proposal(_plan([query(SECOND)]), api=api).state == "invalid"


@pytest.mark.parametrize(
    "expr",
    [
        BOTH,
        IP,
        CORRECT,
        SECOND.replace("peers", "ready"),
        SECOND.replace("peers", "healthy"),
        SECOND.replace("peers", "quantity"),
        SECOND.replace("|", '| select(.metadata.labels["app"]|test("x")) |'),
        MEMBERS.replace(".ports[]?", ".ports[]"),
        SECOND.replace(".ip]", " .name]"),
        SECOND.replace("peers", "ready_members"),
        SECOND.replace("peers", "members"),
    ],
)
def test_no_change_of_unknown_ambiguous_or_already_correct_forms(expr):
    assert _proposal(_plan([query(expr)])).state == "unchanged"


@pytest.mark.parametrize(
    "field,value",
    [
        ("namespace", "other"),
        ("namespace", None),
        ("kind", "EndpointSlice"),
        ("kind", "EndpointSlices"),
        ("field_selector", ""),
        ("field_selector", "null"),
        ("label_selector", "a=b"),
        ("label_selector", ""),
        ("unexpected", None),
    ],
)
def test_no_other_scope_or_explicit_string_selector(field, value):
    prefix = _plan([query(SECOND)])
    fn = prefix[-1]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), field: value})
    assert _proposal(prefix).message is None


@pytest.mark.parametrize(
    "peer", ["malformed", "same", "candidate", "singular", "qualified", "table", "count", "unknown"]
)
@pytest.mark.parametrize("prior", [True, False])
def test_no_first_use_claim_after_unverified_or_parallel_reads(peer, prior):
    other = query(CORRECT if peer == "candidate" else FIRST)
    target = query(SECOND)
    prefix = _plan([other], [target]) if prior else _plan([other, target])
    fn = prefix[2]["tool_calls"][0]["function"]
    if peer == "malformed":
        fn["arguments"] = "{"
    elif peer in ("singular", "qualified", "unknown"):
        kind = {
            "singular": "EndpointSlice",
            "qualified": "endpointslices.discovery.k8s.io",
            "unknown": "unresolved",
        }[peer]
        fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), "kind": kind})
    elif peer in ("table", "count"):
        fn["name"] = "kubernetes_tabular_query" if peer == "table" else "kubernetes_count"
    if prior:
        prefix[3]["name"] = fn["name"]
        prefix[3]["content"] = "unverified"
    assert _proposal(prefix).message is None


def test_prior_configmap_is_not_a_slice_request():
    prefix = _plan([query(".items[]", kind="configmaps", version="v1")], [query(SECOND)])
    assert _proposal(prefix).state == "ready"


def test_policies_do_not_grant_new_approval_or_mutate_other_notices():
    prefix = _plan([query(SECOND)])
    prefix[-1]["tool_calls"][0]["pending_approval"] = False
    assert _proposal(prefix).state == "invalid"


def test_prior_predicate_literals_stay_literal():
    expr = SECOND.replace("|", '| select(.metadata.name == ".ip") |')
    prefix = _plan([query(expr)])
    draft = _proposal(prefix)
    assert draft.state == "ready"
    fn = draft.message["tool_calls"][0]["function"]
    assert json.loads(fn["arguments"])["jq_expr"] == expr.replace("?.ip]", "?]")


def test_three_arms_receive_the_same_17_batches_and_use_actual_results(monkeypatch):
    execute = _executor(monkeypatch)
    prior = preflight._study(execute, preflight.trial._CASES)
    study = preflight._study(execute, preflight.trial._CASES, compare_schema=True)
    for key in ("original", "adopt"):
        assert study["summary"][key] == prior["summary"][key]
        for name, case in study["cases"].items():
            assert case[key] == prior["cases"][name][key]
    stats = study["summary"]["known_slice"]
    assert stats["calls"] == 22 and stats["batches"] == 17
    assert stats["log"] == stats["query"] == stats["complete"] == 9
    assert stats["edits"] == stats["candidates"] == 14 and not stats["lost"]
    assert stats["warnings"] == 16 and stats["review_only"] == stats["repeat_notices"] == 2
    for name, case in study["cases"].items():
        assert case["known_slice"]["repeat_notices"] == int(name in {"log_recovered", "both_recovered"})
    assert stats["blocked"] == 4 and stats["recovered"] == 7 and stats["earlier"] == 1
    assert study["cases"]["parallel"]["known_slice"]["complete_from"] == 2
    assert study["cases"]["clean"]["known_slice"] == study["cases"]["clean"]["original"]
