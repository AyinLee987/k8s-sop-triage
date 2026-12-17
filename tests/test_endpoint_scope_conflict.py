"""Matching request/response envelopes do not prove that returned slices satisfy the filters."""

from copy import deepcopy

import pytest
from test_cart_quote_coach import history
from test_endpoint_overlap_guards import base
from test_endpoint_overlap_review import _exchange

from triage import endpoint_overlap, quote_coach, service_targets

_KEY = "kubernetes.io/service-name"
_SERVICES = ("paymentservice", "shippingservice")
_VALID = ("unfiltered", "either_service")
_CONFLICTS = ("=", "==", "!=", "one_name", "one_service", "wrong_peer")


def _page(rule, service, reverse, wrapped):
    params, data = base()
    if rule in ("=", "==", "!="):
        params["label_selector"] = data["scope"]["label_selector"] = f"{_KEY}{rule}{service}"
    elif rule == "one_name":
        params["field_selector"] = data["scope"]["field_selector"] = f"metadata.name={service}-demo"
    elif rule != "unfiltered":
        names = [service]
        if rule == "either_service":
            names.append(next(name for name in _SERVICES if name != service))
        elif rule == "wrong_peer":
            names.append("cartservice")
        else:
            assert rule == "one_service"
        predicate = " or ".join(f'.metadata.labels["{_KEY}"] == "{name}"' for name in names)
        source, projection = params["jq_expr"].split(" | ", 1)
        params["jq_expr"] = f"{source} | select({predicate}) | {projection}"
    if reverse:
        data["results"].reverse()
    if wrapped:
        params["jq_expr"] = "[" + params["jq_expr"] + "]"
        data.update(matches_found=1, results=[data["results"]])
    return params, data


def _views(params, data):
    # The first two replies independently establish the failed quote and
    # a Service selector change. Only the new reply can establish overlap.
    messages = history("prior")[:4]
    request, reply, _ = _exchange(params, data, "slice-check")
    return (
        endpoint_overlap.assess(params, data),
        service_targets.assess(params, data, [], 4),
        quote_coach.advise([*messages, request, reply]),
    )


@pytest.mark.parametrize("rule", (*_VALID, *_CONFLICTS))
@pytest.mark.parametrize("service", _SERVICES)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("wrapped", [False, True])
def test_returned_services_must_fit_the_request_even_if_scope_was_echoed(rule, service, reverse, wrapped):
    params, data = _page(rule, service, reverse, wrapped)
    original = deepcopy((params, data))
    (state, overlap), targets, note = _views(params, data)
    assert (params, data) == original

    if rule in _CONFLICTS:
        # The same two slices cannot be distinct objects with one name,
        # or carry two different labels when only one of them is admitted.
        assert state != "checked" and overlap is None
        assert targets["state"] != "checked" and targets["items"] == []
        assert not note or not note["shared"]
        return

    assert state == "checked" and overlap["slices"] == overlap["ready_members"] == 2
    (pair,) = overlap["pairs"]
    assert pair["services"] == list(_SERVICES) and pair["shared_targets"] == 1
    assert targets["state"] == "checked"
    assert sorted(item["service"] for item in targets["items"]) == list(_SERVICES)
    assert note["shared"] == [
        {"issued": 3, "turn": 3, "visible_from": 4, "peer": "paymentservice", "shared": 1}
    ]
    assert note["receiver"] == note["method_entry"] == "unknown"
