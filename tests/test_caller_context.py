"""Distinguish an earlier observation from the scope of a pending request."""

from copy import deepcopy

import pytest
from test_caller_comparison import _history, _pages
from test_cart_slice_draft import _logs
from test_decision_correction import _walk
from test_endpoint_overlap_review import _exchange
from test_service_decision import _page

from scripts.cart_slice_dispatch import _batch
from triage import caller_comparison as comp
from triage import service_projection as proj


@pytest.mark.parametrize("name", ["cartservice", "shippingservice", "currencyservice"])
@pytest.mark.parametrize(
    "mode",
    [
        "fixed",
        "all",
        "compact",
        "name_filter",
        "or",
        "test",
        "wrong_filter",
        "label",
        "mixed",
        "scope",
        "unknown",
        "only_port",
        "only_target",
        "no_name",
        "no_protocol",
        "no_selector",
        "other_service",
        "renamed",
        "wrong_path",
        "extra",
    ],
)
def test_only_requests_capable_of_returning_a_full_mapping(name, mode):
    params = _page("service", service=name)[0]
    clause = params["jq_expr"]
    if mode != "fixed":
        params["field_selector"] = None
    if mode == "compact":
        del params["field_selector"]
    if mode == "label":
        params["label_selector"] = "app=" + name
    if mode == "name_filter":
        clause = clause.replace(".items[]", f'.items[] | select(.metadata.name=="{name}")')
    if mode == "or":
        clause = clause.replace(
            ".items[]", f'.items[] | select(.metadata.name=="frontend" or .metadata.name=="{name}")'
        )
    if mode in {"test", "wrong_filter", "mixed"}:
        pattern = {"test": "^frontend$|^" + name + "$", "wrong_filter": "^frontend$", "mixed": ".*"}[mode]
        clause = clause.replace(".items[]", f'.items[] | select(.metadata.name|test("{pattern}"))')
    if mode == "scope":
        params["namespace"] = "private"
    if mode == "unknown":
        params["kind"] = "endpointslices"
    if mode == "other_service":
        params["field_selector"] = "metadata.name=frontend"
    if mode == "extra":
        params["duplicate"] = None
    if mode == "all":
        clause = clause.split("ports:")[0] + "ports:.spec.ports}"
    if mode == "only_port":
        clause = clause.replace(",targetPort", "")
    if mode == "only_target":
        clause = clause.replace("port,targetPort", "targetPort")
    if mode == "no_name":
        clause = clause.replace("name,protocol", "protocol")
    if mode == "no_selector":
        clause = clause.replace("selector:.spec.selector,", "")
    if mode == "no_protocol":
        clause = clause.replace("protocol,", "")
    if mode == "renamed":
        clause = clause.replace("ports:", "port:")
    if mode == "wrong_path":
        clause = clause.replace(".spec.ports", ".spec.other")
    params["jq_expr"] = clause
    before = deepcopy(params)
    assert proj.projects_mapping(params, name) == (mode in {"fixed", "all", "name_filter", "or", "test"})
    assert params == before


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("order", [False, True])
@pytest.mark.parametrize("earlier", ["none", "same", "different", "conflict"])
def test_old_observations_cannot_supply_a_missing_peer(wrapped, order, earlier):
    slices, service, _ = _pages(wrapped=wrapped)
    prefix = []
    if earlier != "none":
        prior = deepcopy(service)
        if earlier in ("different", "conflict"):
            prior[1]["results"][0]["selector"]["app"] = "frontend"
        prefix.extend(_exchange(*prior, "earlier")[:2])
    if earlier == "conflict":
        prefix.extend(_exchange(*service, "later")[:2])
    n = len(prefix) // 2
    for peer in (True, False):
        pending = _history(slices, service, first=order)[0]
        if not peer:
            pending["tool_calls"] = [c for c in pending["tool_calls"] if c["id"] == "slice"]
        issued = n + (1 if order or not peer else 2)
        msgs = [*prefix, pending]
        before = deepcopy(msgs)
        note = comp.context(msgs, issued=issued)
        assert before == msgs and note["turn"] == n + 1
        assert note["slice_issued"] == issued
        assert note["service_requested"] == (n + (2 if order else 1) if peer else None)
        assert note["earlier"]["reads"] == [
            {"issued": i, "turn": i, "visible_from": i + 1} for i in range(1, n + 1)
        ]
        assert note["earlier"]["selector"] == {"none": "unknown", "same": "matches"}.get(earlier, earlier)
        assert note["earlier"]["mapping"] == {"none": "no_service", "conflict": "conflict"}.get(
            earlier, "verified"
        )
        assert all(x not in repr(note) for x in ("frontend", "shippingservice", "private", "grpc", "name"))
        assert not comp.compare([*prefix, *_exchange(*slices, "slice")[:2]], issued=n + 1)


@pytest.mark.parametrize("issued", [0, True, 1.0, [], None, "1", 2, 3])
def test_must_reference_the_selected_slice(issued):
    slices, service, _ = _pages()
    msgs = _history(slices, service)
    assert comp.context(msgs[:1], issued=issued) is None
    assert comp.context(msgs, issued=issued) is None


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("policy", [None, "caller", "fields"])
def test_no_early_receipt_or_context_on_an_unmodified_turn(wrapped, policy):
    messages = [*_logs(), _batch("shippingservice", wrapped, False)]
    actor, actions = _walk(messages, policy)
    assert actions == [False, bool(policy)] and actor.comparison is None
    if policy:
        assert actor.port_context["turn"] == 2
        assert actor.port_context["slice_issued"] == actor.adopted["issued"]
        assert actor.port_context["service_requested"] == (3 if wrapped else 2)
        assert actor.adopted["receipt"] == "awaiting"
    else:
        assert actor.port_context is None
