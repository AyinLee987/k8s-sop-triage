"""Resource name constraints can contradict a valid projection without a tool error."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_decision_ports import _selector
from test_dispatch_outcomes import _checked
from test_drift_metadata_rows import _origin, _page
from test_drift_name_links import _sample
from test_drift_scope_revision import _links
from test_drift_step_links import _linked
from test_drift_step_stream import _line
from test_tool_localization_query import _raw

from triage import decision_drift, decision_pair, query_preflight
from triage import metadata_projection as meta

_FIELD = "metadata.name=cart-blue"
_NAME = '.items[]|select(.metadata.name=="cart-green")|'
_OUTPUT = '{r:.metadata.annotations["deployment.kubernetes.io/revision"]}'
_PARAMS = {
    "kind": "replicasets",
    "namespace": "boutique",
    "field_selector": _FIELD,
    "jq_expr": _NAME + _OUTPUT,
}


def _page_for(rows, total):
    return _selector(_page(rows, _NAME + _OUTPUT, total=total), "field_selector", _FIELD, _FIELD)


@pytest.mark.parametrize(
    "rows,total,outcome",
    [([], 0, "no_diagnostic"), ([], 1, "no_diagnostic"), ([{"r": "8"}], 1, "unverified")],
)
def test_empty_reply_cannot_confirm_a_fault_and_a_conflicting_value_is_untrusted(rows, total, outcome):
    item = _page_for(rows, total)
    row = _checked(item)
    assert row["static_reason"] == "replicaset_name_conflict" and row["static_outcome"] == outcome
    h = _raw([item])["messages"]
    assert decision_pair.inspect(h[:-1])["matches"] == []
    report = decision_drift.locate(h, compacted=False)
    assert report and not decision_drift.verified_actions(report)


@pytest.mark.parametrize(
    "head",
    [
        ".items[]|",
        '.items[]|select(.metadata.name=="cart-blue")|',
        r'.items[]|select(.metadata.name=="cart-bl\u0075e")|',
        '.items[]|select(.metadata.name=="cart-green" or .metadata.name=="cart-blue")|',
        '.items[]|select(.metadata.name|test("^cart-green$"))|',
        '.items[]|select(.metadata.namespace=="cart-green")|',
        '.items[]|select(.metadata.name!="cart-blue")|',
        '.items[]|select(.metadata.name= ="cart-green")|',
        '.items[]|select(.metadata.name=="cart-green")|.metadata|',
        r'.items[]|select(.metadata.name=="\(.metadata.name)")|',
    ],
)
def test_no_warning_for_equivalent_or_unknown_predicates(head):
    assert not meta.name_conflict(_PARAMS | {"jq_expr": head + _OUTPUT})


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "services"},
        {"namespace": None},
        {"namespace": "null"},
        {"namespace": "INVALID"},
        {"field_selector": None},
        {"label_selector": "app=cart"},
        {"field_selector": "metadata.name!=cart-green"},
        {"field_selector": "metadata.name=cart-blue,status.phase=Running"},
        {"field_selector": True},
        {"jq_expr": _NAME + "{a:empty,r:.metadata.annotations}"},
        {"extra": "private"},
        {"jq_expr": _NAME + _OUTPUT + " | .r"},
    ],
)
def test_unsupported_controls_never_inherit_a_nearby_warning(change):
    assert not meta.name_conflict(_PARAMS | change)


def test_conflict_visible_before_receipt_without_supplying_missing_selector():
    req = {"function": {"name": "kubernetes_jq_query", "arguments": json.dumps(_PARAMS)}}
    saved = deepcopy(req)
    assert query_preflight.risk(req, 1, 1) == "replicaset_name_conflict" and req == saved
    source = _origin(names=("cart-blue",), field=_FIELD, pattern="private")
    h = _raw([source], [_page_for([], 1)])["messages"][:5]
    [link] = _links(h)
    assert link["current"]["name_conflict"] is True
    assert "无法同时命中" in link["note"] and "是否有值要看回包" not in link["note"]
    assert "核对显示对象" in link["note"] and "已换工具" in link["note"]
    assert all(v not in str(link) for v in ("cart-blue", "cart-green"))
    assert _linked(_line(h, "tools"))[0]["links"] == [link]


def test_do_not_hide_a_missing_column_under_the_conflict():
    source = _origin(names=("cart-blue",), field=_FIELD)
    page = _selector(_page([], _NAME + "{n:.metadata.name}"), "field_selector", _FIELD, _FIELD)
    [link] = _links(_raw([source], [page])["messages"][:5])
    assert "没有选取" in link["note"] and "无法同时命中" in link["note"]


def test_equivalent_selector_spelling_preserves_raw_differences_and_other_changes():
    h = _sample("services", "A", ("a",), "==")[:5]
    [link] = _links(h)
    current = link["current"]
    assert current["equivalent_name_selector"] is True
    assert ["field_selector", "changed"] in current["changes"] and current["candidate"] == "different"
    assert "改了字段选择器" not in link["note"] and "指定的名称相同" in link["note"]
    assert "少了应用选择器、服务端口" in link["note"]


def test_example_separates_the_previous_selector_from_the_current_query():
    file = Path(__file__).resolve().parents[1] / "examples/drift-name-conflict.json"
    draft = json.loads(file.read_bytes())
    [row] = _linked(json.dumps(draft).encode())
    [link] = row["links"]
    assert row["state"] == "ready" and not row["phase_actions"]
    assert (link["source"]["issued"], link["current"]["issued"]) == (1, 2)
    assert link["current"]["name_conflict"] and link["current"]["equivalent_name_selector"]
    assert "两次 API" in link["note"] and "这条请求中" in link["note"]
    assert "cart-blue" not in link["note"] and "cart-green" not in link["note"]
