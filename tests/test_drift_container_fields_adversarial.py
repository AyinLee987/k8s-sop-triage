"""Direct second-container fields from synthetic visible messages. No jq execution."""

import json

import pytest
from test_drift_prefix_containers import _trace
from test_table_container_evidence import _query
from test_table_container_retry import _failed
from test_tool_localization_query import _raw

_NAME = "other:.spec.template.spec.containers[1].name"
_IMAGE = "pic:.spec.template.spec.containers[1].image"
_EXPR = ".items[] | {name:.metadata.name," + _NAME + "," + _IMAGE + "}"
_ROW = {"name": "private-deploy", "other": "private-sidecar", "pic": "private:v2"}
_SELECTORS = ("field_selector", "label_selector")


def _omit_defaults(call):
    params = call["result"]["params"]
    for key in (*_SELECTORS, "filter_pattern"):
        if key in params and params[key] is None:
            del params[key]
    return call


def _page(expr=_EXPR, rows=(_ROW,), **options):
    return _omit_defaults(_query(expr, rows, **options))


def _messages(*pages, **source):
    return _raw([_omit_defaults(_failed(**source))], list(pages))["messages"]


def test_omitted_selectors_and_table_pattern_with_explicit_null_scope():
    [page] = _trace(_messages(_page()))
    assert page["prior_issued"] == 1 and page["issued"] == 2
    assert page["objects"] == page["second_visible"] == 1


@pytest.mark.parametrize("reply_index", [3, 5])
@pytest.mark.parametrize("key", [*_SELECTORS, "filter_pattern"])
def test_echo_cannot_add_a_null_parameter_missing_from_the_request(reply_index, key):
    messages = _messages(_page())
    sent = messages[reply_index - 1]["tool_calls"][0]["function"]["arguments"]
    reply = messages[reply_index]
    assert key not in json.loads(sent) and sent in reply["content"]
    forged = json.dumps({**json.loads(sent), key: None})
    reply["content"] = reply["content"].replace(sent, forged, 1)
    assert not _trace(messages)


@pytest.mark.parametrize("side", [0, 1], ids=["table", "jq"])
@pytest.mark.parametrize("key", _SELECTORS)
@pytest.mark.parametrize("value", [None, "", "null", "app=private"])
def test_omitted_selector_requires_an_explicit_json_null_in_its_own_scope(side, key, value):
    calls = [_omit_defaults(_failed()), _page()]
    result = calls[side]["result"]
    data = json.loads(result["data"])
    if value is None:
        del data["scope"][key]
    else:
        data["scope"][key] = value
    result["data"] = json.dumps(data)
    assert not _trace(_raw([calls[0]], [calls[1]])["messages"])


def test_same_name_in_another_namespace_does_not_supply_a_second_link():
    foreign = _page(params={"namespace": "other"})
    [page] = _trace(_messages(foreign, _page()))
    assert page["issued"] == 3 and page["second_visible"] == 1


@pytest.mark.parametrize("side", [0, 1], ids=["table", "jq"])
def test_matching_reply_scope_cannot_supply_an_omitted_namespace(side):
    calls = [_omit_defaults(_failed()), _page()]
    del calls[side]["result"]["params"]["namespace"]
    assert not _trace(_raw([calls[0]], [calls[1]])["messages"])


@pytest.mark.parametrize("reply_index", [3, 5])
def test_foreign_identity_in_either_visible_header_prevents_a_link(reply_index):
    messages = _messages(_page())
    reply = messages[reply_index]
    reply["content"] = reply["content"].replace(reply["tool_call_id"], "foreign", 1)
    assert not _trace(messages)


@pytest.mark.parametrize(
    "source,params",
    [
        ({"pattern": "private"}, {}),
        ({"field": "metadata.name=private-deploy"}, {}),
        ({}, {"field_selector": "metadata.name=private-deploy"}),
        ({"label": "tier=private"}, {"label_selector": "tier=other"}),
        ({}, {"label_selector": ""}),
    ],
)
def test_omission_does_not_erase_a_filter_difference(source, params):
    assert not _trace(_messages(_page(params=params), **source))


def test_two_projections_of_the_same_deployment_cannot_supply_one_pair():
    names = _page(_EXPR.replace("," + _IMAGE, ""), [{"name": _ROW["name"], "other": _ROW["other"]}])
    images = _page(_EXPR.replace("," + _NAME, ""), [{"name": _ROW["name"], "pic": _ROW["pic"]}])
    assert not _trace(_messages(names, images))


@pytest.mark.parametrize(
    "expr",
    [
        _EXPR.replace(".metadata.name", ".metadata.namespace"),
        _EXPR.replace(_IMAGE, _IMAGE.replace("[1]", "[0]")),
        _EXPR.replace(_NAME, _NAME.replace("containers", "initContainers")),
    ],
)
def test_unchanged_output_aliases_cannot_authorize_different_paths(expr):
    assert not _trace(_messages(_page(expr)))


@pytest.mark.parametrize(
    "bad",
    [
        dict(_ROW, name="private-other", other=None),
        dict(_ROW, name="private-other", pic=False),
        {"name": "private-other", "other": "private-sidecar"},
        dict(_ROW, other="private-different"),
    ],
)
def test_one_contradictory_or_incomplete_row_invalidates_the_whole_page(bad):
    assert not _trace(_messages(_page(rows=[_ROW, bad])))


@pytest.mark.parametrize("change", [{"total_items_processed": 2}, {"notes": ["partial"]}, {"stderr": ""}])
def test_partial_or_ambiguous_page_cannot_increase_the_count(change):
    [page] = _trace(_messages(_page(), _page(change=change)))
    assert page["issued"] == 2 and page["second_visible"] == 1
