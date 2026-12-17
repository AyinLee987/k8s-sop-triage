"""The response can contradict a valid echo, even with correct tool IDs and body."""

import json

import pytest
from test_endpoint_query import BAD_IP, IP, query
from test_tool_followup_endpoint import _ALIAS
from test_tool_followup_ports import _ports, _proposal, _response
from test_tool_localization_query import _raw

from triage import (
    endpoint_evidence,
    endpoint_groups,
    endpoint_query,
    tool_followup,
    trajectory,
)

_NAME = '.metadata.name=="red"'
_APP = '.metadata.labels["app"]'
_LABEL = _APP + '=="cart"'
_ADDR = "hosts:[.endpoints[]?.addresses[]?]"


def _where(expr, predicate):
    return expr.replace("|", "| select(" + predicate + ") |", 1) if predicate else expr


def _page(expr, row, predicate, *, fields=None, labels=None, wrapped=False, together=False):
    failed = query(_where(IP, predicate), err=BAD_IP)
    good_expr = _where(".items[]|{" + expr + "," + _ADDR + "}", predicate)
    rows = [{**row, "hosts": ["192.0.2.5"]}]
    if wrapped:
        good_expr, rows = "[" + good_expr + "]", [rows]
    reply = query(good_expr, rows)
    for call in (failed, reply):
        data = json.loads(call["result"]["data"])
        for k, v in (("field_selector", fields), ("label_selector", labels)):
            call["result"]["params"][k] = data["scope"][k] = v
        data["total_items_processed"] = 0 if call is failed else 1
        call["result"]["data"] = json.dumps(data)
    return _raw([failed, reply]) if together else _raw([failed], [reply])


def _expect(raw, valid, *, together=False):
    view = endpoint_groups.inspect(raw)
    (group,) = view["groups"]
    assert group["first_full"] == ([2] if valid else [])
    (row,) = tool_followup.audit(raw)["rows"]
    assert bool(row["followups"]) == (valid and not together)
    result = raw["tool_calls"][1]["result"]
    facts = endpoint_evidence.summarize(result["params"], json.loads(result["data"]))
    assert bool(facts) == valid


@pytest.mark.parametrize("together", [False, True])
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("name", ["blue", "red"])
def test_returned_name_constrains_earlier_and_later_snapshots(together, wrapped, name):
    raw = _page("alias:.metadata.name", {"alias": name}, _NAME, wrapped=wrapped, together=together)
    _expect(raw, name == "red", together=together)


@pytest.mark.parametrize(
    "predicate,fields,labels,name,app,valid",
    [
        (_LABEL, None, None, "red", "other", False),
        (_LABEL + " or " + _NAME, None, None, "red", "other", True),
        (_LABEL + " or " + _NAME, None, None, "blue", "cart", True),
        (_LABEL + " or " + _NAME, None, None, "blue", "other", False),
        ('.metadata.labels["missing"]=="x" or ' + _NAME, None, None, "blue", "other", True),
        (r'.metadata.labels["a\u0070p"]=="cart"', None, None, "red", "other", False),
        ('.metadata.labels["app"]|test("^cart$|^pay$")', None, None, "red", "other", False),
        ("", "metadata.name=blue", None, "red", "cart", False),
        ("", "metadata.name!=red", None, "red", "cart", False),
        ("", "metadata.name==red", None, "red", "cart", True),
        ("", None, "app=other", "red", "cart", False),
        ("", None, "app!=cart", "red", "cart", False),
        ("", None, "app=cart", "red", "cart", True),
    ],
)
def test_labeled_or_branches_and_api_selectors(predicate, fields, labels, name, app, valid):
    expr = "app:.metadata.name,slice:" + _APP
    _expect(_page(expr, {"app": name, "slice": app}, predicate, fields=fields, labels=labels), valid)


def test_duplicate_projections_and_projected_namespace_must_agree():
    _expect(_page("a:.metadata.name,b:.metadata.name", {"a": "red", "b": "blue"}, ""), False)
    _expect(_page("a:" + _APP + ",b:" + _APP, {"a": "cart", "b": "shop"}, ""), False)
    _expect(_page("a:.metadata.namespace", {"a": "elsewhere"}, ""), False)


def test_special_port_binding_must_still_obey_the_original_name_filter():
    from test_endpoint_query import ITERATE, REQUIRED

    expr = _where(REQUIRED.replace("{e:", "{key:.metadata.name,e:"), _NAME)
    failed, edit = _proposal(expr, ITERATE)
    for key in ("red", "blue"):
        raw = _raw([failed], [_response(edit, [{**_ports([8080]), "key": key}])])
        (row,) = tool_followup.audit(raw)["rows"]
        assert bool(row["followups"]) == (key == "red")


def test_single_suffix_repair_cannot_cite_an_unrelated_slice():
    expr = _where(_ALIAS.replace("{hosts:", "{key:.metadata.name,hosts:"), _NAME)
    raw = _raw(
        [query(expr.replace("addresses[]?", "addresses[]?.ip"), err=BAD_IP)],
        [query(expr, [{"key": "blue", "hosts": ["192.0.2.1"]}])],
    )
    before, after = endpoint_query.assess(raw, trajectory.review(raw))
    assert "later" not in before and after["review"] == "unsupported"


@pytest.mark.parametrize(
    "all_labels, app, valid",
    [
        ({"app": "cart"}, "cart", True),
        ({"app": "other"}, "cart", False),
        ({"app": "cart"}, "other", False),
        ({}, None, False),
        (None, "cart", False),
    ],
)
def test_whole_label_object_and_single_key_must_agree(all_labels, app, valid):
    expr = "obj:.metadata.labels,s:" + _APP
    _expect(_page(expr, {"obj": all_labels, "s": app}, _LABEL), valid)


def test_later_bad_row_vetoes_all_rows_even_if_it_has_no_address():
    raw = _page("key:.metadata.name", {"key": "red"}, _NAME)
    result = raw["tool_calls"][1]["result"]
    data = json.loads(result["data"])
    data["results"].append({"key": "blue", "hosts": []})
    data["matches_found"] = data["total_items_processed"] = 2
    good = query(result["params"]["jq_expr"], data["results"])
    _expect(_raw([query(_where(IP, _NAME), err=BAD_IP)], [good]), False)
