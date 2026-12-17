"""A repaired log decision can suggest a configuration comparison, never a receiver."""

import json
from copy import deepcopy

import pytest
from test_cart_decision_link import _rows, _step, _trial
from test_cart_rpc_rejection import CART, CONVERT, QUOTE
from test_endpoint_overlap_review import _exchange
from test_service_projection_guards import base

from scripts import service_pair_controls as fixture
from triage import cart_decision
from triage import cart_service_check as check

_BUDGET = {"log_budget": 3, "service_budget": 3}
_SERVICES = ["currencyservice", "cartservice", "shippingservice"]


def _session(reasons=(CONVERT, CART, QUOTE)):
    history, _ = _trial()
    plan = cart_decision.preview(history, budget=3)
    extra = []
    for i, (draft, reason) in enumerate(zip(plan.queries, reasons, strict=True)):
        rows = _rows(i, reason if reason in ("conflict", "missing") else None)
        if reason not in ("conflict", "missing"):
            rows[1]["error"] = reason
        extra.extend(_step(draft, i, rows))
    return history, extra


def _query(name, mode="aligned", cid=None):
    params = fixture._fixed(name, "services")
    _, data = base()
    data["scope"]["field_selector"] = params["field_selector"]
    app = "paymentservice" if mode == "selector" else name
    title, public, target = fixture._PORTS[name]
    port = {"protocol": "TCP", "name": title, "port": public, "targetPort": target + int(mode == "port")}
    data["results"] = [{"name": name, "selector": {"app": app}, "ports": [port]}]
    return _exchange(params, data, cid or "private-call-" + name)[:2]


def _parallel(*pages):
    return [
        {"role": "assistant", "tool_calls": [a["tool_calls"][0] for a, _ in pages]},
        *(b for _, b in reversed(pages)),
    ]


@pytest.mark.parametrize("budget", [0, 1, 2, 3, 4])
def test_mixed_prefix_ties_follow_original_order_and_excess_stays_pending(budget):
    h, x = _session()
    kwargs = {**_BUDGET, "service_budget": budget}
    plan = check.preview(h, x, **kwargs)
    groups = plan.summary["groups"]
    assert [row["service"] for row in groups] == _SERVICES
    assert [row["pairs"] for row in groups] == [1, 1, 1]
    assert [row["state"] for row in groups] == ["selected"] * min(budget, 3) + ["pending"] * max(3 - budget, 0)
    assert plan.queries == tuple(
        {"name": "kubernetes_jq_query", "arguments": fixture._fixed(n, "services")} for n in _SERVICES[:budget]
    )
    result = check.link(h, x, [], **kwargs)
    assert all(row["state"] == "pending" for row in result["groups"])
    assert "private" not in repr(plan) and "jq_expr" not in repr(plan)


def test_rank_by_distinct_pairs_not_pages_and_keep_all_citations():
    h, x = _session((QUOTE, CART, CART))
    result = check.link(h, x, list(_query("cartservice")), **_BUDGET)
    first, second = result["groups"]
    assert first["service"] == "cartservice" and first["pairs"] == 2 and first["state"] == "checked"
    assert [r["line"] for r in first["witnesses"]] == [2, 3]
    assert second["service"] == "shippingservice" and second["state"] == "pending"
    assert result["logs"] == {"recovered": 3, "pending": 0, "conflict": 0, "unresolved": 0}


def test_parallel_responses_are_bound_to_requests_even_with_same_ports():
    h, x = _session()
    services = _parallel(
        *(_query(name, mode) for name, mode in zip(_SERVICES, ("aligned", "port", "selector")))
    )
    before = deepcopy((h, x, services))
    result = check.link(h, x, services, **_BUDGET)
    assert before == (h, x, services)
    assert result["receiver"] == result["method_entry"] == "unknown"
    assert [(r["selector"], r["ports"], r["selected_app"]) for r in result["groups"]] == [
        ("matches", "matches", "currencyservice"),
        ("matches", "different", "cartservice"),
        ("different", "matches", "paymentservice"),
    ]
    assert [r["observation"]["issued"] for r in result["groups"]] == [6, 7, 8]
    assert all(r["state"] == "checked" for r in result["groups"])
    for private in ("private", "issued-call", "jq_expr", "frontend-", "tool_call_id", "session"):
        assert private not in json.dumps(result)


def test_never_dispatch_for_an_unverified_or_unattempted_cart_request():
    h, x = _session(("missing", "conflict", CONVERT))
    plan = check.preview(h, x[:4], **_BUDGET)
    assert plan.summary["logs"] == {"recovered": 0, "pending": 1, "conflict": 1, "unresolved": 1}
    assert plan.queries == () and plan.summary["groups"] == []
    assert check.link(h, x[:4], list(_query(_SERVICES[0])), **_BUDGET) is None
    observed = check.preview(h, x, **_BUDGET)
    assert [g["service"] for g in observed.summary["groups"]] == ["currencyservice"]


@pytest.mark.parametrize(
    "damage", ["foreign", "reply_id", "bad_body", "status", "echo", "alt_args", "images", "port", "selector"]
)
def test_bad_result_does_not_contaminate_parallel_comparisons(damage):
    h, x = _session()
    a, b = _query(_SERVICES[0])
    if damage == "foreign":
        b["name"] = "other"
    if damage == "reply_id":
        b["content"] = b["content"].replace("private-call-currencyservice", "other")
    if damage == "bad_body":
        b["content"] += "garbage"
    if damage == "status":
        b["status"] = "error"
    if damage == "echo":
        b["content"] = b["content"].replace("boutique", "other", 1)
    if damage == "alt_args":
        a["tool_calls"][0]["arguments"] = "{}"
    if damage == "images":
        b["images"] = ["private"]
    if damage == "port":
        b["content"] = b["content"].replace('"targetPort": 7000', '"targetPort": true')
    if damage == "selector":
        b["content"] = b["content"].replace('"app": "currencyservice"', '"app": "unlisted"')
    result = check.link(h, x, _parallel((a, b), _query(_SERVICES[1])), **_BUDGET)
    assert [row["state"] for row in result["groups"]] == ["unverified", "checked", "pending"]
    assert "selected_app" not in result["groups"][0]


@pytest.mark.parametrize(
    "issue", ["wrong_service", "extra", "duplicate", "pending", "orphan", "wrong_budget", "bad_log"]
)
def test_malformed_or_unplanned_actions_are_not_a_match(issue):
    h, x = _session()
    follow = list(_query(_SERVICES[0]))
    opts = dict(_BUDGET)
    if issue == "wrong_service":
        follow = list(_query(_SERVICES[1]))
    if issue == "extra":
        follow.append({"role": "assistant", "content": "final"})
    if issue == "duplicate":
        follow *= 2
    if issue == "pending":
        follow.pop()
    if issue == "orphan":
        follow.pop(0)
    if issue == "wrong_budget":
        opts["service_budget"] = 0
    if issue == "bad_log":
        x[-1]["status"] = "error"
    assert check.link(h, x, follow, **opts) is None


@pytest.mark.parametrize("budget", [True, False, None, 1.0, "3", -1])
def test_invalid_caps(budget):
    h, x = _session()
    assert not check.preview(h, x, log_budget=3, service_budget=budget)


@pytest.mark.parametrize("issue", ["observed", "already_issued", "conflict", "port"])
def test_never_repeat_or_select_an_arbitrary_prior_snapshot(issue):
    h, x = _session((QUOTE, QUOTE, QUOTE))
    prev = list(_query("shippingservice", cid="first"))
    if issue == "already_issued":
        prev.pop()
    if issue in ("conflict", "port"):
        prev.extend(_query("shippingservice", "selector" if issue == "conflict" else "port", cid="another"))
    plan = check.preview(prev + h, x, **_BUDGET)
    assert plan.queries == ()
    assert plan.summary["groups"][0]["state"] == ("conflict" if issue == "port" else issue)


def test_previous_selector_only_disagreement_is_not_erased_by_full_snapshot():
    h, x = _session((QUOTE, QUOTE, QUOTE))
    a, b, _ = _exchange(*base(), "previous")
    result = check.link([a, b, *h], x, list(_query("shippingservice")), **_BUDGET)
    (group,) = result["groups"]
    assert group["state"] == "conflict" and group["prior"] == [1] and "selected_app" not in group


def _prior_port(target, *, unverified_filter=False, label=None):
    args, data = base()
    args["jq_expr"] = args["jq_expr"][:-1] + ", ports:[.spec.ports[] | {port,targetPort}]}"
    args["label_selector"] = data["scope"]["label_selector"] = label
    if unverified_filter:
        args["jq_expr"] = args["jq_expr"].replace(
            ".items[] |", '.items[] | select(.metadata.name | test("^cartservice$")) |'
        )
    data["results"][0].update(
        selector={"app": "shippingservice"}, ports=[{"port": 50051, "targetPort": target}]
    )
    return _exchange(args, data, "earlier")[:2]


@pytest.mark.parametrize("target", [50051, 50053])
@pytest.mark.parametrize("order", ["serial", "parallel", "later"])
def test_partial_and_different_port_values_can_still_be_compared(target, order):
    h, x = _session((QUOTE, QUOTE, QUOTE))
    first = _prior_port(target)
    second = _query("shippingservice", "port")
    if order == "later":
        plan = check.preview([*first, *h], x, **_BUDGET)
        if target == 50051:
            assert plan.queries
        else:
            # A verified differing number is already a configuration observation.
            assert plan.summary["groups"][0]["state"] == "observed"
            return
        state = check.link([*first, *h], x, list(second), **_BUDGET)["groups"][0]["state"]
    else:
        prior = _parallel(first, second) if order == "parallel" else [*first, *second]
        state = check.preview([*prior, *h], x, **_BUDGET).summary["groups"][0]["state"]
    assert state == "conflict"


def test_conflict_survives_unresolved_named_target_and_no_private_port_name_is_exposed():
    h, x = _session((QUOTE, QUOTE, QUOTE))
    a, b, _ = _exchange(*base(), "previous")
    q, r = _query("shippingservice")
    r["content"] = r["content"].replace('"targetPort": 50051', '"targetPort": "privategrpc"')
    result = check.link([a, b, *h], x, [q, r], **_BUDGET)
    assert result["groups"][0]["state"] == "conflict" and "privategrpc" not in json.dumps(result)


@pytest.mark.parametrize("kwargs", [{"label": "app=cartservice"}, {"unverified_filter": True}])
def test_selector_or_regex_of_unproven_scope_cannot_suppress_service_lookup(kwargs):
    h, x = _session((QUOTE, QUOTE, QUOTE))
    plan = check.preview([*_prior_port(50052, **kwargs), *h], x, **_BUDGET)
    assert plan.queries and plan.summary["groups"][0]["prior"] == []
