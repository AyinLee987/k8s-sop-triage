"""Synthetic single-service decisions. No archive, kubectl, jq or model."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange

from scripts import service_pair_controls as fixture
from triage import service_decision as decision

_NAME = "frontend"
_SIDES = {"service": "services", "slice": "endpointslices"}


def _page(side, mode="aligned", *, service=_NAME):
    kind = _SIDES[side]
    params = fixture._fixed(service, kind)
    rows = []
    for page in fixture._fixtures(service, mode)[kind]:
        for obj in page:
            if side == "service":
                rows.append({"name": obj["metadata"]["name"], **obj["spec"]})
            else:
                rows.append(
                    {
                        "svc": obj["metadata"]["labels"]["kubernetes.io/service-name"],
                        "members": [
                            {"addresses": m["addresses"], "ready": m["conditions"].get("ready")}
                            for m in obj["endpoints"]
                        ],
                        "ports": [{k: p.get(k) for k in ("name", "protocol", "port")} for p in obj["ports"]],
                    }
                )
    return params, {
        "scope": {
            **{k: params[k] for k in ("namespace", "field_selector", "label_selector")},
            "resource": kind,
            "api_version": "v1" if side == "service" else "discovery.k8s.io/v1",
        },
        "results": rows,
        "matches_found": len(rows),
        "total_items_processed": len(rows),
        "notes": [],
        "stderr": None,
    }


def _pair(side, mode="aligned", *, service=_NAME, cid=None):
    return _exchange(*_page(side, mode, service=service), cid or "private-" + side)[:2]


def _batch(*pairs):
    if not pairs:
        return []
    return [
        {"role": "assistant", "tool_calls": [req["tool_calls"][0] for req, _ in pairs]},
        *(reply for _, reply in reversed(pairs)),
    ]


@pytest.mark.parametrize("name,mode,need,count", tuple(fixture._matrix()))
def test_actual_mapping_is_not_inferred_from_manifest_or_selector(name, mode, need, count):
    pages = {s: _pair(s, mode, service=name) for s in _SIDES}
    for prior in ((), ("service",), ("slice",), ("service", "slice")):
        history = _batch(*(pages[s] for s in prior))
        before = deepcopy(history)
        missing = [s for s in _SIDES if s not in prior]
        for budget in (0, 1, 2):
            plan = decision.preview(history, name, budget=budget)
            expected = missing[:budget]
            assert plan.summary["selected"] == expected
            assert plan.summary["already_issued"] == list(prior)
            assert plan.summary["deferred"] == missing[budget:]
            assert plan.summary["pending"] == []
            assert plan.queries == tuple(
                {"name": "kubernetes_jq_query", "arguments": fixture._fixed(name, _SIDES[s])} for s in expected
            )
            assert decision.link(history, name, [], budget=budget)["pending"] == expected
            observed = decision.link(history, name, _batch(*(pages[s] for s in expected)), budget=budget)
            assert observed["pending"] == observed["unverified"] == []
            assert observed["selected"] == expected
            assert observed["already_issued"] == list(prior)
            assert observed["deferred"] == missing[budget:]
            if len(prior) + len(expected) == 2:
                assert (observed["need"], observed["target_ready"]) == (need, count)
                assert observed["selector"] == ("different" if mode == "selector" else "matches")
                assert observed["mapping"] == ("different" if mode == "service_target" else "verified")
            else:
                assert observed["target_ready"] is None
                assert observed["need"] not in ("matched", "review_difference", "review_mapping")
            for secret in ("private", "jq_expr", "192.0.2.", "boutique", name):
                assert secret not in repr(plan) + json.dumps(observed)
        assert history == before


@pytest.mark.parametrize("budget", [-1, 3, 1.0, True, False, "2", None])
def test_budget_is_explicit_and_bounded(budget):
    assert decision.preview([], _NAME, budget=budget) is None
    assert decision.link([], _NAME, [], budget=budget) is None


@pytest.mark.parametrize("service", ["frontend ", "unknown", "", None, ["frontend"]])
def test_draft_never_interpolates_user_data(service):
    assert decision.preview([], service, budget=2) is None


def test_pending_and_delayed_history_replies_do_not_issue_duplicates():
    service, a = _pair("service")
    sl, b = _pair("slice")
    plan = decision.preview([service], _NAME, budget=2)
    assert plan.summary["pending"] == plan.summary["already_issued"] == ["service"]
    assert plan.summary["selected"] == ["slice"]
    result = decision.link([service], _NAME, [sl, b, a], budget=1)
    assert result["need"] == "matched" and not result["pending"]
    assert result["evidence"] == {
        "service": [{"issued": 1, "turn": 1, "visible_from": 3}],
        "slice": [{"issued": 2, "turn": 2, "visible_from": 3}],
    }
    incomplete = decision.link([], _NAME, _batch((service, a), (sl, b))[:-1], budget=2)
    assert incomplete["pending"] == ["service"] and incomplete["target_ready"] is None
    assert incomplete["slice_basis"] == 2
    assert decision.link([], _NAME, [service, a], budget=2)["pending"] == ["slice"]


@pytest.mark.parametrize("failure", ["foreign", "status", "scope", "echo", "hidden", "version", "extra"])
@pytest.mark.parametrize("side", _SIDES)
def test_return_must_be_bound_before_it_can_discharge_either_side(side, failure):
    params, data = _page(side)
    if failure == "scope":
        data["scope"]["namespace"] = "private"
    if failure == "version":
        data["scope"]["api_version"] = "private"
    a, b, _ = _exchange(params, data, "private")
    if failure == "foreign":
        b["name"] = "wrong_tool"
    if failure == "status":
        b["status"] = "error"
    if failure == "echo":
        b["content"] = b["content"].replace("boutique", "private", 1)
    if failure == "hidden":
        b["images"] = ["private"]
    if failure == "extra":
        a["tool_calls"][0]["arguments"] = "{}"
    batch = _batch(*((a, b) if s == side else _pair(s) for s in _SIDES))
    result = decision.link([], _NAME, batch, budget=2)
    assert result["unverified"] == [side] and result["target_ready"] is None
    assert result["need"] == side and result["evidence"][side] == []
    assert decision.preview(batch, _NAME, budget=2).queries == ()


@pytest.mark.parametrize("failure", ["wrong", "reverse", "budget", "extra", "duplicate", "orphan", "unknown"])
def test_unplanned_queries_cannot_be_attached(failure):
    history, budget = [], 2
    batch = _batch(_pair("service"), _pair("slice"))
    if failure == "wrong":
        batch = _batch(_pair("service", service="shippingservice"))
    if failure == "reverse":
        batch[0]["tool_calls"].reverse()
    if failure == "budget":
        budget = 1
    if failure == "extra":
        batch.append({"role": "user", "content": "private"})
    if failure == "duplicate":
        history = list(_pair("service"))
    if failure == "orphan":
        batch.pop(0)
    if failure == "unknown":
        history = [{"role": "assistant", "tool_calls": "not a list"}]
    assert decision.link(history, _NAME, batch, budget=budget) is None


def _partial(*, target=8080, app="frontend"):
    params, data = _page("service")
    params["jq_expr"] = params["jq_expr"].replace("name,protocol,port,targetPort", "port,targetPort")
    row = data["results"][0]
    row.update(selector={"app": app}, ports=[{"port": 80, "targetPort": target}])
    return _exchange(params, data, "partial")[:2]


@pytest.mark.parametrize("change", [{"target": 9999}, {"app": "paymentservice"}])
def test_partial_service_contradiction_is_not_overwritten_by_complete_reply(change):
    history = _batch(_partial(**change), _pair("slice"))
    assert decision.preview(history, _NAME, budget=1).summary["selected"] == ["service"]
    result = decision.link(history, _NAME, _pair("service"), budget=1)
    assert result["need"] == result["mapping"] == "conflict"
    assert result["selector"] == ("conflict" if "app" in change else "matches")
    assert result["target_ready"] is None
    assert decision.preview([*history, *_pair("service")], _NAME, budget=2).queries == ()


def test_slice_disagreement_is_preserved_no_matter_which_arrived_first():
    batch = _batch(_pair("service"), _pair("slice"), _pair("slice", "public_port", cid="other"))
    for replies in (batch[1:], reversed(batch[1:])):
        result = decision.preview([batch[0], *replies], _NAME, budget=2).summary
        assert result["need"] == "conflict"
        assert result["selector"] == "matches"
        assert result["target_ready"] is result["slice_basis"] is None


def test_do_not_merge_members_across_multiservice_pages_or_double_count_repeats():
    params, data = _page("slice", "public_port")
    params["label_selector"] = data["scope"]["label_selector"] = None
    data["results"].append(_page("slice", service="frontend-external")[1]["results"][0])
    data.update(matches_found=2, total_items_processed=2)
    history = _batch(_pair("service"), _exchange(params, data, "broad")[:2])
    result = decision.preview(history, _NAME, budget=1).summary
    assert result["need"] == "review_difference" and result["target_ready"] == 0
    same = _batch(_pair("slice"), _pair("slice", cid="repeat"), _pair("service"))
    result = decision.preview(same, _NAME, budget=2).summary
    assert result["target_ready"] == 1 and result["slice_basis"] == 2


@pytest.mark.parametrize("failure", ["service_label", "app", "regex", "unknown", "name", "wrong_service"])
def test_unverifiable_scope_or_selector_does_not_waive_a_lookup(failure):
    side = "service" if failure in ("service_label", "app", "regex") else "slice"
    params, data = _page(side)
    if failure == "service_label":
        params["label_selector"] = data["scope"]["label_selector"] = "app=frontend"
    if failure == "app":
        params["field_selector"] = data["scope"]["field_selector"] = None
        data["results"][0]["selector"] = {}
    if failure == "regex":
        params["jq_expr"] = params["jq_expr"].replace(
            ".items[] |", '.items[] | select(.metadata.name | test("private")) |'
        )
    if failure == "unknown":
        params["label_selector"] = data["scope"]["label_selector"] = "private=frontend"
    if failure == "name":
        params["field_selector"] = data["scope"]["field_selector"] = "metadata.name=private"
    if failure == "wrong_service":
        params["label_selector"] = data["scope"]["label_selector"] = "kubernetes.io/service-name=other"
    history = _exchange(params, data, "private")[:2]
    result = decision.preview(history, _NAME, budget=2).summary
    assert result["need"] == "both" and result["selected"] == ["service", "slice"]
    assert result["evidence"][side] == []


@pytest.mark.parametrize(
    "expression,ok",
    [
        ('.metadata.labels["kubernetes.io/service-name"]=="frontend"', True),
        ('.metadata.labels["kubernetes.io/service-name"]=="frontend-external"', False),
        ('.metadata.labels["kubernetes.io/service-name"]|test("^frontend$")', False),
        ('.metadata.labels["app"]=="frontend"', False),
        ('.metadata.name=="private"', False),
    ],
)
def test_slice_projection_filters_must_be_independently_verifiable(expression, ok):
    params, data = _page("slice")
    params["jq_expr"] = params["jq_expr"].replace(".items[] |", ".items[] | select(" + expression + ") |")
    history = _batch(_pair("service"), _exchange(params, data, "test")[:2])
    result = decision.preview(history, _NAME, budget=1).summary
    assert result["need"] == ("matched" if ok else "slice")
    assert result["selected"] == ([] if ok else ["slice"])


def test_incomplete_or_unusable_port_values_cannot_suppress_a_single_service_read():
    params, data = _page("service")
    params["field_selector"] = data["scope"]["field_selector"] = None
    data["results"][0]["ports"][0]["targetPort"] = True
    history = _batch(_pair("slice"), _exchange(params, data, "old")[:2])
    result = decision.preview(history, _NAME, budget=1).summary
    assert result["target_ready"] is None
    assert result["selected"] == ["service"] and result["mapping"] == "unresolved"


def test_a_reply_to_an_unrelated_pending_query_cannot_enter_link():
    req, reply = _pair("service", service="shippingservice")
    assert decision.link([req], _NAME, [reply], budget=2) is None


@pytest.mark.parametrize(
    "pattern,accepted",
    [
        ("^frontend$", True),
        ("frontend|cart", True),
        ("cart|^front", True),
        ("end$", True),
        ("^frontend-external$", False),
        ("ront$", False),
        ("^end", False),
        ("front.*", False),
        ("front|", False),
        ("", False),
        ("^front(end)?$", False),
        ("f[r]ontend", False),
    ],
)
def test_service_filter_literals_are_checked_without_executing_a_saved_pattern(pattern, accepted):
    params, data = _page("service")
    params["jq_expr"] = params["jq_expr"].replace(
        ".items[] |", ".items[] | select(.metadata.name | test(" + json.dumps(pattern) + ")) |"
    )
    old = _exchange(params, data, "by-name")[:2]
    plan = decision.preview(old, _NAME, budget=2)
    assert plan.summary["selected"] == (["slice"] if accepted else ["service", "slice"])


def test_every_service_in_a_filtered_page_must_satisfy_the_same_condition():
    params, data = _page("service")
    params["field_selector"] = data["scope"]["field_selector"] = None
    params["jq_expr"] = params["jq_expr"].replace(
        ".items[] |", '.items[] | select(.metadata.name | test("^frontend$")) |'
    )
    data["results"] += _page("service", service="cartservice")[1]["results"]
    data.update(matches_found=2, total_items_processed=2)
    assert decision.preview(_exchange(params, data, "by-name")[:2], _NAME, budget=2).summary["need"] == "both"


def test_namespace_only_field_selector_is_not_a_slice_name_restriction():
    params, data = _page("slice")
    params["field_selector"] = data["scope"]["field_selector"] = "metadata.namespace=boutique"
    batch = _batch(_pair("service"), _exchange(params, data, "filtered")[:2])
    assert decision.preview(batch, _NAME, budget=2).summary["need"] == "matched"


@pytest.mark.parametrize("order", ["older", "newer", "parallel"])
def test_full_explicit_not_ready_page_prevents_stale_match(order):
    params, data = _page("slice")
    data["results"][0]["members"][0]["ready"] = False
    negative = _exchange(params, data, "not-ready")[:2]
    params, data = _page("slice")
    params["label_selector"] = data["scope"]["label_selector"] = None
    positive = _exchange(params, data, "ready")[:2]
    first = list(_pair("service"))
    if order == "parallel":
        messages = first + _batch(positive, negative)
    elif order == "older":
        messages = first + list(negative) + list(positive)
    else:
        messages = first + list(positive) + list(negative)
    result = decision.preview(messages, _NAME, budget=2).summary
    assert result["need"] == "conflict" and result["target_ready"] is None


def _named_slice(name, mode, number):
    params, data = _page("slice", mode)
    params["jq_expr"] = params["jq_expr"].replace("{svc:", "{name:.metadata.name,svc:")
    params["field_selector"] = data["scope"]["field_selector"] = "metadata.name=" + name
    data["results"][0]["name"] = name
    data["results"][0]["members"][0]["addresses"] = ["192.0.2." + str(number)]
    return params, data


@pytest.mark.parametrize("combined", [True, False])
def test_same_ready_port_conflict_on_one_page_or_two(combined):
    p1, d1 = _named_slice("frontend-one", "aligned", 1)
    p2, d2 = _named_slice("frontend-two", "public_port", 2)
    if combined:
        p1["field_selector"] = d1["scope"]["field_selector"] = None
        d1["results"].extend(d2["results"])
        d1.update(matches_found=2, total_items_processed=2)
        pages = [_exchange(p1, d1, "combined")[:2]]
    else:
        pages = [_exchange(p1, d1, "one")[:2], _exchange(p2, d2, "two")[:2]]
    result = decision.preview(_batch(_pair("service"), *pages), _NAME, budget=2).summary
    assert result["need"] == "conflict" and result["target_ready"] is None


def test_named_slice_without_ready_members_cannot_replace_service_wide_read():
    page = _exchange(*_named_slice("frontend-one", "unknown_ready", 1), "single")[:2]
    result = decision.preview(_batch(_pair("service"), page), _NAME, budget=2).summary
    assert result["need"] == "slice" and result["selected"] == ["slice"]
