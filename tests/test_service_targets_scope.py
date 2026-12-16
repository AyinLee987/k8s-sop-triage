"""The echoed selector is not a substitute for each projected Service's name."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_projection_guards import EXPR, base
from test_service_targets_history import history

from triage import (
    service_projection,
    service_requirements,
    service_targets,
    trajectory,
    turn_replay,
)


def _scope(field, *, select=None, wrapped=False):
    p, d = base()
    p["field_selector"] = d["scope"]["field_selector"] = field
    if select:
        p["jq_expr"] = EXPR.replace("|", "| select(" + select + ") |", 1)
    if wrapped:
        p["jq_expr"] = "[" + p["jq_expr"] + "]"
        d["results"] = [d["results"]]
    return p, d


@pytest.mark.parametrize(
    "field,allowed",
    [
        (None, True),
        ("", True),
        ("metadata.name=shippingservice", True),
        ("metadata.name==shippingservice", True),
        ("metadata.name!=frontend", True),
        ("metadata.name!=shippingservice", False),
        ("metadata.name=paymentservice", False),
        ("metadata.namespace=boutique,metadata.name=shippingservice", True),
        ("metadata.namespace!=other", True),
        ("metadata.namespace!=boutique", False),
        ("metadata.namespace=other", False),
        ("metadata.name=shippingservice,metadata.name=frontend", False),
        ("metadata.name=shippingservice,metadata.name!=shippingservice", False),
        ("metadata.name =shippingservice", False),
        ("metadata.name=", False),
        ("metadata.name=shippingservice,", False),
        ("other.name=shippingservice", False),
        ("null", False),
    ],
)
@pytest.mark.parametrize("wrapped", [True, False])
def test_actual_service_name_and_namespace_must_satisfy_each_field(field, allowed, wrapped):
    p, d = _scope(field, wrapped=wrapped)
    before = deepcopy((p, d))
    view = service_projection.summarize(p, d)
    assert (view is not None) == allowed
    assert (p, d) == before
    if allowed:
        assert view["items"][0]["service"] == "shippingservice"
        assert view["items"][0]["selected_app"] == "paymentservice"


@pytest.mark.parametrize(
    "select,allowed",
    [
        ('.metadata.name=="frontend"', False),
        ('.metadata.name=="frontend" or .metadata.name=="shippingservice"', True),
        ('.metadata.name=="paymentservice" or .metadata.name=="frontend"', False),
        (r'.metadata.name=="shippingser\u0076ice"', True),
        ('.metadata.name=="shippingservice or .metadata.name"', False),
        ('.metadata.name|test("^shipping")', True),
    ],
)
def test_plain_name_predicates_are_constraints_but_regex_is_never_run(select, allowed):
    p, d = _scope(None, select=select)
    assert bool(service_projection.summarize(p, d)) == allowed


def test_scope_and_jq_constraints_must_agree_even_when_only_one_result_is_returned():
    p, d = _scope("metadata.name=shippingservice", select='.metadata.name=="frontend"')
    assert not service_projection.summarize(p, d)
    p, d = _scope("metadata.name=shippingservice", select='.metadata.name=="shippingservice"')
    d["total_items_processed"] = 2
    assert not service_projection.summarize(p, d)
    p, d = _scope(None, select='.metadata.name=="shippingservice"')
    d.update(matches_found=2, total_items_processed=2)
    d["results"].append({"name": "frontend", "selector": {"app": "frontend"}})
    assert not service_projection.summarize(p, d)


@pytest.mark.parametrize("order", ["prior", "future"])
def test_a_consistent_wrong_name_in_the_request_scope_and_saved_echo_does_not_supply_a_mapping(order):
    raw = history(order)
    saved = raw["tool_calls"][0]
    p = saved["result"]["params"]
    data = json.loads(saved["result"]["data"])
    p["field_selector"] = data["scope"]["field_selector"] = "metadata.name=emailservice"
    q, m, record = _exchange(p, data, saved["tool_call_id"])
    raw["tool_calls"][0] = record
    i = 0 if order == "prior" else 2
    raw["messages"][i : i + 2] = [q, m]
    [row] = service_targets.inspect(raw)["rows"]
    [item] = row["items"]
    assert item["mapping"] == "no_service" and not item["service_calls"] and item["counts"] is None
    assert not service_requirements.inspect(raw)["pages"][0]["items"][0]["later"]
    event = turn_replay.project(raw, trajectory.review(raw))["events"][0]
    assert event["response"] == "verified" and "service_reply" not in event
