"""Ordered, later jq evidence for a specific Deployment table failure. All records are synthetic."""

import json
from copy import deepcopy

import pytest
from test_query_comparison import entry
from test_table_container_retry import _deployment, _failed
from test_tool_checklist_columns import _review
from test_tool_followup_receipts import _CONFLICTS, _damage
from test_tool_localization_query import _raw

from scripts import container_projection_controls as controls
from triage import container_projection as cp
from triage import tool_checklist

_EXPR = ".items[] | {name: .metadata.name, containers: [.spec.template.spec.containers[] | {name, image}]}"
_RICH = (
    ".items[] | { generation: .metadata.generation, name:.metadata.name,"
    " containers:[.spec.template.spec.containers[] | {name, image, env:[.env[]? | {key:.name,val:.value}]}]}"
)
_ONE = {"name": "private-app", "image": "private:v1"}
_TWO = {"name": "private-aux", "image": "private:v2"}
_BASE = {"name": "private-deploy", "containers": [_ONE, _TWO]}
_SCOPE = {"namespace": "boutique", "label_selector": None, "field_selector": None}
_SUMMARY = {
    "objects": 1,
    "with_versions": False,
    "no_second": 0,
    "second_visible": 1,
    "second_missing_image": 0,
    "unknown_array": 0,
}


def _query(expr=_EXPR, rows=(_BASE,), *, params=None, change=None, scope=None):
    fields = {**_SCOPE, **(params or {})}
    response = {"resource": "deployments", "api_version": "apps/v1", **fields, **(scope or {})}
    obj = entry(expr=expr, rows=len(rows), change={**fields, "kind": "deployments"}, scope=response)
    result = obj["result"]
    body = json.loads(result["data"])
    body.update(results=deepcopy(rows), total_items_processed=len(rows))
    body.update(change or {})
    result["data"] = json.dumps(body)
    return obj


def _check(*turns):
    return _review(_raw(*turns))[0].get("container_links", [])


def _summary(query):
    result = query["result"]
    return cp.summarize(result["params"], json.loads(result["data"]))


def test_application_and_control_agree_on_fixed_ordered_fields_and_all_distinct_outcomes():
    assert cp.ORDERED == controls._EXPRESSIONS["ordered"]
    pages = controls._pages("reverse_split")
    rows = [controls._expect(obj, "ordered") for page in pages for obj in page]
    (link,) = _check([_failed()], [_query(cp.ORDERED, rows)])
    assert link == {
        "objects": 8,
        "with_versions": True,
        "no_second": 1,
        "second_visible": 4,
        "second_missing_image": 2,
        "unknown_array": 1,
        "for_calls": [1],
        "call": 2,
        "turn": 2,
        "visible_from": 3,
    }


def test_names_only_direct_projection_with_extra_metadata_does_not_leak_arguments_or_values():
    extra = {"env": [{"key": "private-key", "val": "private-value"}]}
    visible = {**_BASE, "generation": 7, "containers": [{**_ONE, **extra}, {**_TWO, **extra}]}
    raw = _raw([_failed()], [_query(_RICH, [visible])])
    raw["tool_calls"].reverse()
    view, note = _review(raw)
    assert view["first_preview"] == view["reply_links"] == []
    assert view["rows"][0]["action"] == "manual"
    assert view["container_links"] == [{**_SUMMARY, "for_calls": [2], "call": 1, "turn": 2, "visible_from": 3}]
    assert "表格 #2" in note and "查询 #1" in note and "第 3 轮可见" in note
    assert "不能指认" in note and "缺少成对" in note and "private" not in note + str(view)


def test_no_interchange_between_unsupported_missing_entries_empty_lists_and_empty_query():
    absent = _query(rows=[{"name": "private", "containers": None}])
    assert _summary(absent) is None
    no_second = _query(rows=[{**_BASE, "containers": [_ONE]}])
    sparse = _query(rows=[{**_BASE, "containers": [_ONE, {"name": "private-gap", "image": None}, _TWO]}])
    empty = _query(rows=[])
    links = _check([_failed()], [no_second], [sparse], [empty], [absent])
    assert [(r["objects"], r["no_second"], r["second_missing_image"], r["second_visible"]) for r in links] == [
        (1, 1, 0, 0),
        (1, 0, 1, 0),
        (0, 0, 0, 0),
    ]
    assert "空列表" in _review(_raw([_failed()], [empty]))[1]


@pytest.mark.parametrize(
    "expr",
    [
        _EXPR.replace("containers[]", "containers[]?"),
        _EXPR.replace("containers[]", "containers[1]"),
        _EXPR.replace("containers[]", "initContainers[]"),
        _EXPR.replace("containers[]", "containers[] | select(.ready)"),
        _EXPR.replace("containers[]", "containers | reverse | .[]"),
        _EXPR.replace("containers[]", "containers[] | .sidecar"),
        _EXPR.replace("name, image", "name, image:.tag"),
        _EXPR.replace("name, image", "name, image, image:.image"),
        _EXPR.replace("name, image", 'name, image:(.image // "default")'),
        _EXPR.replace("name, image", "name, image,"),
        _EXPR.replace("name, image", "name:.image, image"),
        _EXPR.replace(".metadata.name", ".metadata.uid"),
        _EXPR.replace(".metadata.name", ".metadata.name, name:.metadata.name"),
        _EXPR.replace(".metadata.name", ".metadata.name # other\n"),
        _EXPR.replace(".items[]", ".items[]?"),
        _EXPR + " | .",
        _EXPR[:-1],
        _EXPR + " #tail",
        _EXPR + " " * 8192,
        _EXPR.replace("containers:", "containers: ") + " | empty",
        controls._EXPRESSIONS["images"],
        controls._EXPRESSIONS["second"],
    ],
)
def test_only_unmodified_projection_paths_and_order_are_eligible(expr):
    assert _summary(_query(expr)) is None


@pytest.mark.parametrize(
    "change",
    [
        {"total_items_processed": 2},
        {"matches_found": True},
        {"notes": ["partial"]},
        {"stderr": "private"},
        {"stderr": ""},
        {"results": [{**_BASE, "containers": [_ONE, _ONE]}]},
        {"results": [{**_BASE, "containers": [_ONE, {"name": "private-x"}]}]},
        {"results": [{**_BASE, "containers": [_ONE, {**_TWO, "image": False}]}]},
        {"results": [{**_BASE, "containers": [_ONE, {**_TWO, "name": ""}]}]},
        {"results": [{**_BASE, "containers": [_ONE, {**_TWO, "image": "  "}]}]},
        {"results": [{**_BASE, "name": None}]},
        {"results": [{**_BASE, "extra": "private"}]},
        {"results": [_BASE, _BASE], "matches_found": 2, "total_items_processed": 2},
    ],
)
def test_reject_changed_population_unusable_names_and_damaged_receipts(change):
    assert _summary(_query(change=change)) is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("uid", None),
        ("uid", ""),
        ("uid", "repeat"),
        ("resourceVersion", 0),
        ("resourceVersion", ""),
        ("namespace", "elsewhere"),
    ],
)
def test_guarded_projection_requires_uid_version_and_namespace_on_every_object(field, value):
    pages = controls._pages("single")
    rows = [controls._expect(obj, "ordered") for obj in pages[0]]
    rows[0][field] = rows[1]["uid"] if value == "repeat" else value
    assert _summary(_query(cp.ORDERED, rows)) is None


@pytest.mark.parametrize(
    "source,later",
    [
        (_failed(pattern="private"), _query()),
        (_failed(label="app=private"), _query()),
        (_failed(field="metadata.name=private"), _query()),
        (_failed(), _query(params={"label_selector": ""})),
        (_failed(), _query(scope={"api_version": "other/v1"})),
        (_failed(), _query(scope={"resource": "pods"})),
        (_failed(), _query(params={"namespace": "other"})),
        (_failed(field="null"), _query(params={"field_selector": "null"})),
        (_deployment(count=1), _query()),
    ],
)
def test_no_link_for_cross_scope_text_filtered_unverified_or_successful_source(source, later):
    assert not _check([source], [later])


def test_order_and_visibility_are_independent_of_archive_order_or_another_same_tool_result():
    assert not _check([_query()], [_failed()])
    assert not _check([_failed(), _query()])
    raw = _raw([_failed()], [_query()])
    raw["messages"][3], raw["messages"][4] = raw["messages"][4], raw["messages"][3]
    assert "container_links" not in tool_checklist.inspect(raw)
    pair = {"label_selector": "app=private"}
    reduced = _deployment(
        "SYNTH_1:.metadata.name,IMG_A:.spec.template.spec.containers[0].image",
        count=1,
        label=pair["label_selector"],
    )
    raw = _raw([_failed(label=pair["label_selector"])], [reduced], [_query(params=pair)])
    view, _ = _review(raw)
    assert view["rows"][0]["column_review"]["later"][0]["relation"] == "dropped"
    assert view["container_links"][0]["call"] == 3


@pytest.mark.parametrize("number", [1, 3])
@pytest.mark.parametrize("conflict", _CONFLICTS)
def test_a_shared_later_reply_is_counted_once_and_cannot_restore_an_unbound_source(number, conflict):
    raw = _raw([_failed(), _failed()], [_query()], [_query()])
    expected = [{**_SUMMARY, "call": n, "turn": n - 1, "visible_from": n, "for_calls": [1, 2]} for n in (3, 4)]
    assert tool_checklist.inspect(raw)["container_links"] == expected
    _damage(raw, number, conflict)
    saved = deepcopy(raw)
    if number == 1:
        expected = [{**item, "for_calls": [2]} for item in expected]
    else:
        expected = expected[1:]
    assert tool_checklist.inspect(raw)["container_links"] == expected
    assert raw == saved


@pytest.mark.parametrize(
    "field,linked",
    [
        ("metadata.name=private-deploy", True),
        ("metadata.name==private-deploy", True),
        ("metadata.name!=other", True),
        ("metadata.name=other", False),
        ("metadata.name!=private-deploy", False),
        ("metadata.name=private-deploy,metadata.name!=private-deploy", False),
    ],
)
def test_same_args_still_require_compatible_object_names(field, linked):
    assert bool(_check([_failed(field=field)], [_query(params={"field_selector": field})])) is linked
